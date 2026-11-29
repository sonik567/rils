"""Live-запись: запись трансляции в буфер, автоматические клипы по громким моментам и ручной ролик."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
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

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.app_platform.paths import data_dir
from ai_video_editor.core.ad_templates import AdTemplateError, AdTemplateStore
from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import ASPECTS, CODECS, FPS_OPTIONS, SHORT_SIDES, ExportSettings
from ai_video_editor.core.formatting import format_duration
from ai_video_editor.core.live import LiveError, LiveRecorder, LiveState, resolve_stream
from ai_video_editor.core.live_pipeline import DetectorConfig, LivePipeline, PipelineState
from ai_video_editor.core.live_split import split_last
from ai_video_editor.core.media import MediaError, probe
from ai_video_editor.core.overlay import make_finisher
from ai_video_editor.core.split_screen import default_layout
from ai_video_editor.core.resources import limited, run_limited
from ai_video_editor.ui.ad_choice import AdChoice
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

STATUS_TITLES = {
    "idle": "Не запущено",
    "recording": "Идёт запись",
    "reconnecting": "Переподключение",
    "stopped": "Остановлено",
    "failed": "Ошибка",
}


class _Bridge(QObject):
    """Передаёт состояния и готовые клипы из фоновых потоков в интерфейс через сигналы Qt."""

    changed = Signal(object)
    pipeline = Signal(object)
    clip = Signal(object)


class LivePage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.recorder: LiveRecorder | None = None
        self.pipeline: LivePipeline | None = None
        self._resolve_worker: TaskWorker | None = None
        self._clip_worker: TaskWorker | None = None
        self._stop_worker: TaskWorker | None = None
        self._split_recorders: tuple[LiveRecorder, LiveRecorder] | None = None
        self._split_resolve_worker: TaskWorker | None = None
        self._split_stop_worker: TaskWorker | None = None
        self._split_clip_worker: TaskWorker | None = None
        self._bridge = _Bridge(self)
        self._bridge.changed.connect(self._on_state)
        self._bridge.pipeline.connect(self._on_pipeline_state)
        self._bridge.clip.connect(self._on_auto_clip)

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

        self.auto_enabled = QCheckBox("Искать громкие моменты и делать клипы")
        self.auto_enabled.setChecked(True)
        self.pre_roll = QSpinBox()
        self.pre_roll.setRange(0, 600)
        self.pre_roll.setSuffix(" с")
        self.pre_roll.setValue(15)
        self.post_roll = QSpinBox()
        self.post_roll.setRange(0, 600)
        self.post_roll.setSuffix(" с")
        self.post_roll.setValue(10)
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(1.0, 30.0)
        self.threshold.setDecimals(1)
        self.threshold.setSuffix(" dB")
        self.threshold.setValue(6.0)
        self.cooldown = QSpinBox()
        self.cooldown.setRange(5, 3600)
        self.cooldown.setSuffix(" с")
        self.cooldown.setValue(30)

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

        self.ad = AdChoice(AdTemplateStore(ctx.db))

        self.start_btn = QPushButton("Начать запись")
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.start_recording)
        self.pause_btn = QPushButton("Пауза анализа")
        self.pause_btn.setCheckable(True)
        self.pause_btn.setEnabled(False)
        self.pause_btn.toggled.connect(self._toggle_pause)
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
        self.pipeline_label = QLabel("")
        self.pipeline_label.setObjectName("hint")
        self.pipeline_label.setWordWrap(True)
        self.message = QLabel("")
        self.message.setObjectName("hint")
        self.message.setWordWrap(True)

        source = QGroupBox("Источник")
        form = QFormLayout(source)
        form.addRow("Ссылка:", self.url)
        form.addRow("Сегмент записи:", self.segment)
        form.addRow("Хранить в буфере:", self.buffer)

        auto = QGroupBox("Автоматические клипы")
        grid = QGridLayout(auto)
        grid.addWidget(self.auto_enabled, 0, 0, 1, 4)
        grid.addWidget(QLabel("Сколько до события:"), 1, 0)
        grid.addWidget(self.pre_roll, 1, 1)
        grid.addWidget(QLabel("Сколько после:"), 1, 2)
        grid.addWidget(self.post_roll, 1, 3)
        grid.addWidget(QLabel("Порог громкости:"), 2, 0)
        grid.addWidget(self.threshold, 2, 1)
        grid.addWidget(QLabel("Пауза между событиями:"), 2, 2)
        grid.addWidget(self.cooldown, 2, 3)
        hint = QLabel("Громкий сегмент — это тот, что громче медианы предыдущих не меньше чем на порог. "
                      "Это эвристика по звуку, не распознавание содержания.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        grid.addWidget(hint, 3, 0, 1, 4)

        clip = QGroupBox("Ролик из последних секунд (вручную) и формат всех клипов")
        clip_form = QFormLayout(clip)
        clip_form.addRow("Длина ручного ролика:", self.clip_len)
        clip_form.addRow("Формат:", self.aspect)
        clip_form.addRow("Разрешение:", self.short_side)
        clip_form.addRow("Кадров/с:", self.fps)
        clip_form.addRow("Кодек:", self.codec)
        clip_form.addRow(self.ad)
        clip_form.addRow(self.clip_btn)

        buttons = FlowBox()
        buttons.addWidget(self.start_btn)
        buttons.addWidget(self.pause_btn)
        buttons.addWidget(self.stop_btn)
        buttons.addStretch(1)

        self.split_url2 = QLineEdit()
        self.split_url2.setPlaceholderText("Вторая ссылка (второй эфир для сплита)")
        self.split_start_btn = QPushButton("Запустить два эфира")
        self.split_start_btn.setObjectName("primary")
        self.split_start_btn.clicked.connect(self.start_split)
        self.split_save_btn = QPushButton("Сохранить сплит-ролик из последних секунд")
        self.split_save_btn.setEnabled(False)
        self.split_save_btn.clicked.connect(self.save_split)
        self.split_stop_btn = QPushButton("Остановить оба эфира")
        self.split_stop_btn.setObjectName("danger")
        self.split_stop_btn.setEnabled(False)
        self.split_stop_btn.clicked.connect(self.stop_split)
        self.split_status = QLabel("Сплит эфиров не запущен")
        self.split_status.setObjectName("hint")
        self.split_status.setWordWrap(True)
        split_box = QGroupBox("Сплит двух эфиров в одном кадре")
        split_layout = QVBoxLayout(split_box)
        split_hint = QLabel("Первая ссылка — из блока «Источник». Оба потока пишутся в буфер, "
                            "и по кнопке берутся последние секунды обоих. Потоки начинаются в разное время, "
                            "поэтому совмещение идёт по концу буферов: рассинхрон может быть около длины сегмента.")
        split_hint.setObjectName("hint")
        split_hint.setWordWrap(True)
        split_form = QFormLayout()
        split_form.addRow("Вторая ссылка:", self.split_url2)
        split_buttons = FlowBox()
        split_buttons.addWidget(self.split_start_btn)
        split_buttons.addWidget(self.split_stop_btn)
        split_buttons.addWidget(self.split_save_btn)
        split_layout.addWidget(split_hint)
        split_layout.addLayout(split_form)
        split_layout.addWidget(split_buttons)
        split_layout.addWidget(self.split_status)

        title = QLabel("Прямой эфир")
        title.setObjectName("title")
        intro = QLabel(
            "Запись идёт в буфер на диске сегментами. Громкие моменты превращаются в клипы автоматически "
            "и попадают в библиотеку. Ролик из последних секунд можно собрать вручную. "
            "Начало клипа совпадает с границей сегмента, поэтому точность около длины сегмента."
        )
        intro.setObjectName("hint")
        intro.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(intro)
        layout.addWidget(source)
        layout.addWidget(auto)
        layout.addWidget(clip)
        layout.addWidget(split_box)
        layout.addWidget(buttons)
        layout.addWidget(self.status)
        layout.addWidget(self.details)
        layout.addWidget(self.pipeline_label)
        layout.addWidget(self.message)
        layout.addStretch(1)

    # Запись

    def start_recording(self) -> None:
        url = self.url.text().strip()
        if not url:
            QMessageBox.information(self, "Прямой эфир", "Вставьте ссылку на трансляцию.")
            return
        if not self.ctx.ffmpeg:
            QMessageBox.warning(self, "Прямой эфир", "Не найден ffmpeg.")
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
            if self.auto_enabled.isChecked():
                self.pipeline = self._make_pipeline(folder)
                self.pipeline.start()
            else:
                self.pipeline = None
                self.recorder.start()
        except (LiveError, OSError) as exc:
            self.recorder = None
            self._fail(str(exc))
            return
        self.stop_btn.setEnabled(True)
        self.clip_btn.setEnabled(True)
        self.pause_btn.setEnabled(self.pipeline is not None)
        self.pause_btn.setChecked(False)
        self.message.setText(f"Папка записи: {folder}")

    def _make_pipeline(self, folder: Path) -> LivePipeline:
        if self.recorder is None:
            raise LiveError("Запись не запущена")
        settings = self._clip_settings()
        encoder = self.ctx.encoder_for(settings.codec)
        if encoder is None:
            raise LiveError("Нет работающего энкодера для выбранного кодека")
        finisher = self._finisher(encoder, folder / "ad_text")
        governor = self.ctx.governor

        def finish(raw: Path, final: Path) -> Path:
            if finisher is None:
                return raw
            produced = finisher(raw)  # слои накладываются на сохранённый клип
            return produced.replace(final)

        return LivePipeline(
            self.recorder,
            folder / "moments",
            self.ctx.ffmpeg,
            encoder,
            settings,
            pre_roll=float(self.pre_roll.value()),
            post_roll=float(self.post_roll.value()),
            detector=DetectorConfig(threshold_db=float(self.threshold.value()),
                                    cooldown=float(self.cooldown.value())),
            run_limited=lambda fn: run_limited(governor, fn),
            finish=finish,
            on_state=self._bridge.pipeline.emit,
            on_clip=self._bridge.clip.emit,
        )

    def _finisher(self, encoder: Encoder, text_dir: Path):
        """Шаг наложения по выбору рекламного шаблона. None — реклама не нужна."""
        try:
            template = self.ad.template()
        except AdTemplateError as exc:
            raise LiveError(str(exc)) from exc
        return make_finisher(template, self.ctx.ffmpeg, self.ctx.ffprobe or "ffprobe", encoder, text_dir)

    def _clip_settings(self) -> ExportSettings:
        return ExportSettings(
            aspect=self.aspect.currentData(),
            short_side=int(self.short_side.currentData()),
            fps=int(self.fps.currentData()),
            codec=self.codec.currentData(),
        )

    def _fail(self, message: str) -> None:
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.pause_btn.setEnabled(False)
        self._set_status("failed", message)

    def _toggle_pause(self, paused: bool) -> None:
        if self.pipeline is None:
            return
        if paused:
            self.pipeline.pause()
            self.pause_btn.setText("Продолжить анализ")
        else:
            self.pipeline.resume()
            self.pause_btn.setText("Пауза анализа")

    def stop_recording(self) -> None:
        if self.recorder is None:
            return
        self.stop_btn.setEnabled(False)
        self.pause_btn.setEnabled(False)
        target = self.pipeline if self.pipeline is not None else self.recorder
        worker = TaskWorker(lambda _report, _cancel: target.stop(), self)
        worker.finished.connect(self._on_stopped)
        self._stop_worker = worker
        self.message.setText("Останавливаем запись и дособираем клипы…")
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
            self.pause_btn.setEnabled(False)

    def _on_pipeline_state(self, state: PipelineState) -> None:
        queue = "идёт сборка" if state.rendering else "очередь пуста" if state.pending == 0 else f"в очереди {state.pending}"
        mode = "анализ на паузе" if state.paused else "анализ идёт"
        self.pipeline_label.setText(
            f"{mode} · моментов: {state.moments} · клипов готово: {state.clips_done} · "
            f"ошибок клипов: {state.clips_failed} · {queue}"
            + (f"\n{state.last_message}" if state.last_message else "")
        )

    def _set_status(self, key: str, text: str) -> None:
        title = STATUS_TITLES.get(key, "Ожидание адреса" if key == "resolving" else key)
        self.status.setText(f"{title}: {text}" if text and key != "recording" else title)

    # Live-split

    def start_split(self) -> None:
        url1 = self.url.text().strip()
        url2 = self.split_url2.text().strip()
        if not url1 or not url2:
            QMessageBox.information(self, "Сплит эфиров", "Вставьте обе ссылки: из блока «Источник» и вторую.")
            return
        if not self.ctx.ffmpeg:
            QMessageBox.warning(self, "Сплит эфиров", "Не найден ffmpeg.")
            return
        if self._split_recorders is not None or self._split_resolve_worker is not None:
            return
        self.split_start_btn.setEnabled(False)
        self.split_status.setText("Получаем адреса обоих эфиров…")

        worker = TaskWorker(lambda _report, _cancel: (resolve_stream(url1), resolve_stream(url2)), self)
        worker.succeeded.connect(lambda pair: self._begin_split(str(pair[0]), str(pair[1])))
        worker.failed.connect(self._split_failed)
        worker.finished.connect(lambda: setattr(self, "_split_resolve_worker", None))
        self._split_resolve_worker = worker
        worker.start()

    def _begin_split(self, direct1: str, direct2: str) -> None:
        folder = data_dir() / "live_split" / datetime.now().strftime("%Y%m%d-%H%M%S")
        started: list[LiveRecorder] = []
        try:
            for name, direct in (("a", direct1), ("b", direct2)):
                rec = LiveRecorder(direct, folder / name, self.ctx.ffmpeg,
                                   segment_seconds=int(self.segment.value()),
                                   buffer_seconds=int(self.buffer.value()))
                rec.start()
                started.append(rec)
        except (LiveError, OSError) as exc:
            for rec in started:
                rec.stop(timeout=5)
            self._split_failed(str(exc))
            return
        self._split_recorders = (started[0], started[1])
        self.split_stop_btn.setEnabled(True)
        self.split_save_btn.setEnabled(True)
        self.split_status.setText(f"Оба эфира пишутся. Папка: {folder}")

    def _split_failed(self, message: str) -> None:
        self.split_start_btn.setEnabled(True)
        self.split_status.setText(f"Не удалось запустить сплит: {message}")

    def stop_split(self) -> None:
        if self._split_recorders is None or self._split_clip_worker is not None:
            return
        first, second = self._split_recorders
        self.split_stop_btn.setEnabled(False)
        self.split_save_btn.setEnabled(False)
        worker = TaskWorker(lambda _report, _cancel: (first.stop(), second.stop()), self)
        worker.finished.connect(self._on_split_stopped)
        self._split_stop_worker = worker
        self.split_status.setText("Останавливаем оба эфира…")
        worker.start()

    def _on_split_stopped(self) -> None:
        self._split_recorders = None
        self.split_start_btn.setEnabled(True)
        self.split_status.setText("Сплит эфиров остановлен")

    def save_split(self) -> None:
        if self._split_recorders is None or self._split_clip_worker is not None:
            return
        first, second = self._split_recorders
        if first.available_end() <= 0 or second.available_end() <= 0:
            QMessageBox.information(self, "Сплит эфиров", "Оба источника ещё не записали сегменты. Подождите.")
            return
        settings = self._clip_settings()
        encoder: Encoder | None = self.ctx.encoder_for(settings.codec)
        if encoder is None:
            QMessageBox.warning(self, "Сплит эфиров", "Нет работающего энкодера для выбранного кодека.")
            return
        try:
            finisher = self._finisher(encoder, first.workdir.parent / "ad_text")
        except LiveError as exc:
            QMessageBox.warning(self, "Сплит эфиров", str(exc))
            return
        seconds = float(self.clip_len.value())
        out = first.workdir.parent / f"live_split_{datetime.now().strftime('%H%M%S')}.mp4"
        layout = default_layout(settings.aspect)
        ffmpeg = self.ctx.ffmpeg

        def job(report, cancel):
            report(0.1, "Сборка сплит-ролика")
            clip = split_last(first, second, seconds, out, settings, encoder, ffmpeg, layout=layout,
                              work_dir=out.parent / "split_parts", cancel=cancel)
            if finisher is None:
                return clip
            report(0.7, "Наложение рекламы")
            return finisher(clip).replace(out)

        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.succeeded.connect(lambda path: self._add_to_library(Path(str(path)), "Сплит эфиров"))
        worker.failed.connect(lambda msg: QMessageBox.warning(self, "Сплит эфиров", msg))
        worker.finished.connect(lambda: setattr(self, "_split_clip_worker", None))
        self._split_clip_worker = worker
        self.split_status.setText("Собираем сплит-ролик из буферов обоих эфиров…")
        worker.start()

    # Клипы

    def _on_auto_clip(self, path) -> None:
        self._add_to_library(Path(str(path)), f"Автоклип: {Path(str(path)).name}")

    def save_clip(self) -> None:
        if self.recorder is None or self._clip_worker is not None:
            return
        if self.recorder.available_end() <= 0:
            QMessageBox.information(self, "Ролик", "В буфере пока нет записанных сегментов. Подождите несколько секунд.")
            return
        settings = self._clip_settings()
        encoder: Encoder | None = self.ctx.encoder_for(settings.codec)
        if encoder is None:
            QMessageBox.warning(self, "Ролик", "Нет работающего энкодера для выбранного кодека.")
            return
        seconds = float(self.clip_len.value())
        segs = self.recorder.read_index()
        has_audio = self._has_audio(segs[-1].path)
        out = self.recorder.workdir / f"live_clip_{datetime.now().strftime('%H%M%S')}.mp4"
        recorder = self.recorder
        ffmpeg = self.ctx.ffmpeg

        try:
            finisher = self._finisher(encoder, recorder.workdir / "ad_text")
        except LiveError as exc:
            QMessageBox.warning(self, "Ролик", str(exc))
            return

        def job(report, cancel):
            report(0.1, "Сборка ролика")
            clip = recorder.clip_last(seconds, out, settings, encoder, ffmpeg, cancel=cancel, has_audio=has_audio)
            if finisher is None:
                return clip
            report(0.6, "Наложение рекламы")
            return finisher(clip).replace(out)

        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.succeeded.connect(lambda path: self._add_to_library(Path(str(path)), "Ролик"))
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

    def _add_to_library(self, path: Path, label: str) -> None:
        if not self.ctx.ffprobe:
            self.message.setText(f"{label} готов: {path}. Нет ffprobe, в библиотеку не добавлен.")
            return
        try:
            info = probe(path, self.ctx.ffprobe)
            self.ctx.db.add_library_item(info, "clip", None, path.stat().st_size)
            self.message.setText(f"{label} готов и добавлен в библиотеку: {path}")
        except (MediaError, OSError):
            self.message.setText(f"{label} готов: {path}. В библиотеку не добавлен.")

    def shutdown(self) -> None:
        target = self.pipeline if self.pipeline is not None else self.recorder
        if target is not None:
            target.stop(timeout=5)
        if self._split_recorders is not None:
            for rec in self._split_recorders:
                rec.stop(timeout=5)
