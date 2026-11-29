"""Прямой эфир: программа смотрит трансляцию и сама вырезает лучшие моменты с субтитрами.

Сам эфир не сохраняется: хранится только короткий кольцевой буфер, который удаляется при остановке.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.app_platform.paths import data_dir
from ai_video_editor.core import subtitles as subs
from ai_video_editor.core.ad_templates import AdTemplateError, AdTemplateStore
from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import ASPECTS, SHORT_SIDES, ExportSettings
from ai_video_editor.core.live import LiveError, LiveRecorder, resolve_stream
from ai_video_editor.core.ad_insert import AdError
from ai_video_editor.core.live_cutter import CutterConfig, LiveMomentCutter
from ai_video_editor.core.media import MediaError, probe
from ai_video_editor.core.overlay import make_finisher
from ai_video_editor.ui.ad_choice import AdChoice
from ai_video_editor.ui.ad_insert_box import AdInsertBox
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.ui.subtitle_panel import DEFAULT_PRESET
from ai_video_editor.ui.workers import TaskWorker

# Буфер хранит последние секунды эфира только для нарезки. Больше его не нужно.
SEGMENT_SECONDS = 4


class _Bridge(QObject):
    """Передаёт сообщения и готовые ролики из фонового потока в интерфейс."""

    message = Signal(object)
    clip = Signal(object)


class LivePage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.cutter: LiveMomentCutter | None = None
        self._resolve_worker: TaskWorker | None = None
        self._stop_worker: TaskWorker | None = None
        self._bridge = _Bridge(self)
        self._bridge.message.connect(self._on_message)
        self._bridge.clip.connect(self._on_clip)
        self.ad = AdChoice(AdTemplateStore(self.ctx.db))
        self.ad_insert = AdInsertBox(self.ctx)
        self._build_ui()

    # Интерфейс -----------------------------------------------------------------

    def _build_ui(self) -> None:
        title = QLabel("Прямой эфир")
        title.setObjectName("title")
        intro = QLabel("Вставьте ссылку на эфир. Программа смотрит его, сама находит лучшие моменты, "
                       "накладывает субтитры и складывает ролики в библиотеку. Сам эфир не сохраняется.")
        intro.setObjectName("hint")
        intro.setWordWrap(True)

        source = QGroupBox("Эфир")
        source_layout = QVBoxLayout(source)
        self.url = QLineEdit()
        self.url.setPlaceholderText("Ссылка на трансляцию (YouTube, Twitch и другие)")
        form = QFormLayout()
        form.addRow("Ссылка:", self.url)
        self.start_btn = QPushButton("Начать просмотр и нарезку")
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.start_watching)
        self.stop_btn = QPushButton("Остановить")
        self.stop_btn.setObjectName("danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_watching)
        buttons = FlowBox()
        buttons.addWidget(self.start_btn)
        buttons.addWidget(self.stop_btn)
        self.status = QLabel("Не запущено")
        self.status.setObjectName("status")
        self.status.setWordWrap(True)
        source_layout.addLayout(form)
        source_layout.addWidget(buttons)
        source_layout.addWidget(self.status)

        settings = QGroupBox("Как нарезать")
        grid = QFormLayout(settings)
        self.chunk = QSpinBox()
        self.chunk.setRange(20, 300)
        self.chunk.setValue(60)
        self.chunk.setSuffix(" с")
        self.overlap = QSpinBox()
        self.overlap.setRange(0, 30)
        self.overlap.setValue(10)
        self.overlap.setSuffix(" с")
        self.per_chunk = QSpinBox()
        self.per_chunk.setRange(1, 5)
        self.per_chunk.setValue(1)
        self.min_score = QDoubleSpinBox()
        self.min_score.setRange(0.0, 1.0)
        self.min_score.setSingleStep(0.05)
        self.min_score.setValue(0.0)
        self.target = QSpinBox()
        self.target.setRange(10, 60)
        self.target.setValue(30)
        self.target.setSuffix(" с")
        self.subtitles = QCheckBox("Накладывать субтитры на каждый ролик")
        self.subtitles.setChecked(True)
        self.aspect = QComboBox()
        for key in ASPECTS:
            self.aspect.addItem(key, key)
        self.short_side = QComboBox()
        for side in SHORT_SIDES:
            self.short_side.addItem(f"{side} px", side)
        self.short_side.setCurrentIndex(SHORT_SIDES.index(1080))
        grid.addRow("Кусок для анализа:", self.chunk)
        grid.addRow("Перекрытие кусков:", self.overlap)
        grid.addRow("Моментов из куска:", self.per_chunk)
        grid.addRow("Мин. оценка (0–1):", self.min_score)
        grid.addRow("Длительность ролика:", self.target)
        grid.addRow(self.subtitles)
        grid.addRow("Формат:", self.aspect)
        grid.addRow("Качество:", self.short_side)
        grid.addRow(self.ad)
        grid.addRow(self.ad_insert)
        hint = QLabel("Кусок анализируется, пока эфир идёт дальше. Если анализ медленнее эфира, "
                      "отставание растёт и старые куски пропадают: увеличьте длину куска или ставьте "
                      "меньшее качество.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        grid.addRow(hint)

        results = QGroupBox("Найденные ролики")
        results_layout = QVBoxLayout(results)
        self.clips = QListWidget()
        self.clips.setMinimumHeight(140)
        self.message = QLabel("")
        self.message.setObjectName("hint")
        self.message.setWordWrap(True)
        results_layout.addWidget(self.clips, 1)
        results_layout.addWidget(self.message)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(title)
        layout.addWidget(intro)
        layout.addWidget(source)
        layout.addWidget(settings)
        layout.addWidget(results, 1)

    # Запуск ------------------------------------------------------------------

    def start_watching(self) -> None:
        url = self.url.text().strip()
        if not url:
            QMessageBox.information(self, "Прямой эфир", "Вставьте ссылку на трансляцию.")
            return
        if not self.ctx.ffmpeg:
            QMessageBox.warning(self, "Прямой эфир", "Не найден ffmpeg.")
            return
        if self._resolve_worker is not None or self.cutter is not None:
            return
        self.status.setText("Получаем адрес эфира…")
        self.start_btn.setEnabled(False)
        worker = TaskWorker(lambda _report, _cancel: resolve_stream(url), self)
        worker.succeeded.connect(lambda direct: self._begin(str(direct)))
        worker.failed.connect(self._fail)
        worker.finished.connect(lambda: setattr(self, "_resolve_worker", None))
        self._resolve_worker = worker
        worker.start()

    def _begin(self, direct: str) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        settings = self._clip_settings()
        encoder: Encoder | None = self.ctx.encoder_for(settings.codec)
        if encoder is None:
            self._fail("Нет работающего энкодера для видео.")
            return
        try:
            ad_settings = self.ad_insert.settings()
            ad_settings.validate()
            config = CutterConfig(
                chunk_seconds=float(self.chunk.value()),
                overlap_seconds=float(self.overlap.value()),
                per_chunk=int(self.per_chunk.value()),
                min_score=float(self.min_score.value()),
                target_seconds=float(self.target.value()),
                subtitles=self.subtitles.isChecked(),
            )
            buffer_seconds = int(config.chunk_seconds + config.overlap_seconds + 60)
            recorder = LiveRecorder(direct, data_dir() / "live" / stamp, self.ctx.ffmpeg,
                                    segment_seconds=SEGMENT_SECONDS, buffer_seconds=buffer_seconds)
            style = subs.preset_style(DEFAULT_PRESET) if config.subtitles else None
            finisher = self._finisher(encoder, data_dir() / "live" / stamp / "ad")
            self.cutter = LiveMomentCutter(
                recorder, data_dir() / "live_clips" / stamp, data_dir() / "live_cache", self.ctx.ffmpeg,
                encoder, settings, config, style,
                on_clip=lambda path: self._bridge.clip.emit(self._apply_ad(path, finisher)),
                on_message=self._bridge.message.emit,
                ad=ad_settings, ffprobe=self.ctx.ffprobe or "ffprobe",
            )
            self.cutter.start()
        except (LiveError, OSError, AdTemplateError, AdError) as exc:
            self.cutter = None
            self._fail(str(exc))
            return
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.status.setText("Эфир смотрится, первый ролик появится после первого куска")

    def _finisher(self, encoder: Encoder, text_dir: Path):
        """Шаг наложения рекламы по выбору. None — реклама не нужна."""
        try:
            template = self.ad.template()
        except AdTemplateError as exc:
            raise LiveError(str(exc)) from exc
        return make_finisher(template, self.ctx.ffmpeg, self.ctx.ffprobe or "ffprobe", encoder, text_dir)

    @staticmethod
    def _apply_ad(path: Path, finisher) -> Path:
        """Выполняется в фоновом потоке нарезчика."""
        if finisher is None:
            return path
        return finisher(path).replace(path)

    def _clip_settings(self) -> ExportSettings:
        return ExportSettings(aspect=self.aspect.currentData(), short_side=int(self.short_side.currentData()),
                              fps=30, codec="h264")

    # Остановка ---------------------------------------------------------------

    def stop_watching(self) -> None:
        if self.cutter is None or self._stop_worker is not None:
            return
        cutter = self.cutter
        self.stop_btn.setEnabled(False)
        self.status.setText("Останавливаем просмотр и удаляем буфер эфира…")
        worker = TaskWorker(lambda _report, _cancel: cutter.stop(), self)
        worker.finished.connect(self._on_stopped)
        self._stop_worker = worker
        worker.start()

    def _on_stopped(self) -> None:
        self.cutter = None
        self._stop_worker = None
        self.start_btn.setEnabled(True)
        self.status.setText("Остановлено. Эфир не сохранён, готовые ролики остались в библиотеке.")

    def _fail(self, message: str) -> None:
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.status.setText(f"Ошибка: {message}")

    # Результаты --------------------------------------------------------------

    def _on_message(self, text: object) -> None:
        self.message.setText(str(text))

    def _on_clip(self, path: object) -> None:
        clip = Path(str(path))
        item = QListWidgetItem(clip.name)
        item.setToolTip(str(clip))
        self.clips.insertItem(0, item)
        self._add_to_library(clip)

    def _add_to_library(self, path: Path) -> None:
        if not self.ctx.ffprobe:
            return
        try:
            info = probe(path, self.ctx.ffprobe)
            self.ctx.db.add_library_item(info, "clip", None, path.stat().st_size)
        except (MediaError, OSError):
            self.message.setText(f"Ролик готов, но в библиотеку не добавлен: {path}")

    def shutdown(self) -> None:
        if self.cutter is not None:
            self.cutter.stop(timeout=5)
            self.cutter = None
