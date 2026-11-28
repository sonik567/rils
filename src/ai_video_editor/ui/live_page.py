"""Live-запись: запись трансляции в буфер и сохранение последних секунд как ролика."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.app_platform.paths import data_dir
from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import ASPECTS, CODECS, FPS_OPTIONS, SHORT_SIDES, ExportSettings
from ai_video_editor.core.formatting import format_duration
from ai_video_editor.core.live import LiveError, LiveRecorder, LiveState, resolve_stream
from ai_video_editor.core.media import MediaError, probe
from ai_video_editor.core.resources import limited
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

STATUS_TITLES = {
    "idle": "Не запущено",
    "recording": "Идёт запись",
    "reconnecting": "Переподключение",
    "stopped": "Остановлено",
    "failed": "Ошибка",
}


class _StateBridge(QObject):
    """Передаёт состояние записи из фонового потока в интерфейс через сигнал Qt."""

    changed = Signal(object)


class LivePage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.recorder: LiveRecorder | None = None
        self._resolve_worker: TaskWorker | None = None
        self._clip_worker: TaskWorker | None = None
        self._stop_worker: TaskWorker | None = None
        self._bridge = _StateBridge(self)
        self._bridge.changed.connect(self._on_state)

        self.url = QLineEdit()
        self.url.setPlaceholderText("Ссылка на трансляцию (Twitch, YouTube Live или прямой HLS/m3u8)")
        self.segment = QSpinBox()
        self.segment.setRange(2, 30)
        self.segment.setSuffix(" с")
        self.segment.setValue(4)
        self.buffer = QSpinBox()
        self.buffer.setRange(0, 24 * 3600)
        self.buffer.setSpecialValueText("всё (без ограничения)")
        self.buffer.setSuffix(" с")
        self.buffer.setValue(900)
        self.clip_len = QSpinBox()
        self.clip_len.setRange(3, 600)
        self.clip_len.setSuffix(" с")
        self.clip_len.setValue(30)
        self.aspect = QComboBox()
        for key in ASPECTS:
            self.aspect.addItem(key, key)
        self.short_side = QComboBox()
        for value in SHORT_SIDES:
            self.short_side.addItem(str(value), value)
        self.fps = QComboBox()
        for value in FPS_OPTIONS:
            self.fps.addItem(str(value), value)
        self.codec = QComboBox()
        for value in CODECS:
            self.codec.addItem("H.264" if value == "h264" else "H.265", value)
        defaults = ExportSettings()
        self.aspect.setCurrentIndex(self.aspect.findData(defaults.aspect))
        self.short_side.setCurrentIndex(self.short_side.findData(defaults.short_side))
        self.fps.setCurrentIndex(self.fps.findData(defaults.fps))
        self.codec.setCurrentIndex(self.codec.findData(defaults.codec))

        self.start_btn = QPushButton("Начать запись")
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.start_recording)
        self.stop_btn = QPushButton("Остановить")
        self.stop_btn.setObjectName("danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_recording)
        self.clip_btn = QPushButton("Сохранить последние секунды как ролик")
        self.clip_btn.setEnabled(False)
        self.clip_btn.clicked.connect(self.save_clip)
        self.status = QLabel(STATUS_TITLES["idle"])
        self.status.setObjectName("subtitle")
        self.details = QLabel("")
        self.details.setObjectName("hint")
        self.details.setWordWrap(True)
        self.message = QLabel("")
        self.message.setObjectName("hint")
        self.message.setWordWrap(True)

        source = QGroupBox("Источник")
        form = QFormLayout(source)
        form.addRow("Ссылка:", self.url)
        form.addRow("Сегмент записи:", self.segment)
        form.addRow("Хранить в буфере:", self.buffer)

        clip = QGroupBox("Ролик из последних секунд")
        clip_form = QFormLayout(clip)
        clip_form.addRow("Длина:", self.clip_len)
        clip_form.addRow("Формат:", self.aspect)
        clip_form.addRow("Разрешение:", self.short_side)
        clip_form.addRow("FPS:", self.fps)
        clip_form.addRow("Кодек:", self.codec)
        clip_form.addRow(self.clip_btn)

        buttons = QHBoxLayout()
        buttons.addWidget(self.start_btn)
        buttons.addWidget(self.stop_btn)
        buttons.addStretch(1)

        title = QLabel("Live-запись")
        title.setObjectName("title")
        hint = QLabel(
            "Запись идёт в буфер на диске сегментами. Ролик собирается из последних секунд без перекодирования всей трансляции. "
            "Начало клипа совпадает с границей сегмента, поэтому точность около длины сегмента."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addWidget(source)
        layout.addLayout(buttons)
        layout.addWidget(self.status)
        layout.addWidget(self.details)
        layout.addWidget(self.message)
        layout.addWidget(clip)
        layout.addStretch(1)

    # Запись

    def start_recording(self) -> None:
        url = self.url.text().strip()
        if not url:
            QMessageBox.information(self, "Live-запись", "Вставьте ссылку на трансляцию.")
            return
        if not self.ctx.ffmpeg:
            QMessageBox.warning(self, "Live-запись", "Не найден ffmpeg.")
            return
        if self._resolve_worker is not None or (self.recorder and self.recorder.running):
            return
        self._set_status("resolving", "Получаем адрес потока…")
        self.start_btn.setEnabled(False)

        worker = TaskWorker(lambda _report, _cancel: resolve_stream(url), self)
        worker.succeeded.connect(lambda direct: self._begin(str(direct)))
        worker.failed.connect(lambda msg: self._fail(msg))
        worker.finished.connect(lambda: setattr(self, "_resolve_worker", None))
        self._resolve_worker = worker
        worker.start()

    def _begin(self, direct: str) -> None:
        folder = data_dir() / "live" / datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            self.recorder = LiveRecorder(
                direct,
                folder,
                self.ctx.ffmpeg,
                segment_seconds=int(self.segment.value()),
                buffer_seconds=int(self.buffer.value()),
                on_state=self._bridge.changed.emit,
            )
            self.recorder.start()
        except (LiveError, OSError) as exc:
            self._fail(str(exc))
            return
        self.stop_btn.setEnabled(True)
        self.clip_btn.setEnabled(True)
        self.message.setText(f"Папка записи: {folder}")

    def _fail(self, message: str) -> None:
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self._set_status("failed", message)

    def stop_recording(self) -> None:
        if self.recorder is None:
            return
        self.stop_btn.setEnabled(False)
        recorder = self.recorder
        worker = TaskWorker(lambda _report, _cancel: recorder.stop(), self)
        worker.finished.connect(self._on_stopped)
        self._stop_worker = worker
        worker.start()

    def _on_stopped(self) -> None:
        self.start_btn.setEnabled(True)
        self.clip_btn.setEnabled(self.recorder is not None and bool(self.recorder.read_index()))
        self._set_status("stopped", "Запись остановлена")

    def _on_state(self, state: LiveState) -> None:
        self._set_status(state.status, state.message)
        self.details.setText(
            f"Записано в буфере: {format_duration(state.buffered)} · сегментов: {state.segments} · "
            f"переподключений: {state.reconnects}"
        )
        if state.status == "failed":
            self.start_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)

    def _set_status(self, key: str, text: str) -> None:
        title = STATUS_TITLES.get(key, "Ожидание адреса" if key == "resolving" else key)
        self.status.setText(f"{title}: {text}" if text and key != "recording" else title)

    # Клип

    def save_clip(self) -> None:
        if self.recorder is None or self._clip_worker is not None:
            return
        segs = self.recorder.read_index()
        if not segs:
            QMessageBox.information(self, "Ролик", "В буфере пока нет записанных сегментов. Подождите несколько секунд.")
            return
        encoder: Encoder | None = self.ctx.encoder_for(self.codec.currentData())
        if encoder is None:
            QMessageBox.warning(self, "Ролик", "Нет работающего энкодера для выбранного кодека.")
            return
        settings = ExportSettings(
            aspect=self.aspect.currentData(),
            short_side=int(self.short_side.currentData()),
            fps=int(self.fps.currentData()),
            codec=self.codec.currentData(),
        )
        seconds = float(self.clip_len.value())
        has_audio = self._has_audio(segs[-1].path)
        out = self.recorder.workdir / f"live_clip_{datetime.now().strftime('%H%M%S')}.mp4"
        recorder = self.recorder
        ffmpeg, ffprobe = self.ctx.ffmpeg, self.ctx.ffprobe

        def job(report, cancel):
            report(0.1, "Сборка ролика")
            return recorder.clip_last(seconds, out, settings, encoder, ffmpeg, cancel=cancel, has_audio=has_audio)

        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.succeeded.connect(lambda path: self._on_clip_done(Path(str(path)), ffprobe))
        worker.failed.connect(lambda msg: QMessageBox.warning(self, "Ролик", msg))
        worker.finished.connect(lambda: setattr(self, "_clip_worker", None))
        self._clip_worker = worker
        self.message.setText("Собираем ролик из буфера…")
        worker.start()

    def _has_audio(self, sample: Path) -> bool:
        if not self.ctx.ffprobe:
            return True
        try:
            return probe(sample, self.ctx.ffprobe).has_audio
        except MediaError:
            return True

    def _on_clip_done(self, path: Path, ffprobe: str) -> None:
        try:
            info = probe(path, ffprobe)
            self.ctx.db.add_library_item(info, "clip", None, path.stat().st_size)
            self.message.setText(f"Ролик готов и добавлен в библиотеку: {path}")
        except (MediaError, OSError):
            self.message.setText(f"Ролик готов: {path}. В библиотеку не добавлен.")

    def shutdown(self) -> None:
        if self.recorder is not None:
            self.recorder.stop(timeout=5)
