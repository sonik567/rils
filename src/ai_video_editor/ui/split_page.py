"""Split Screen: два видео в одном кадре. Источники выбираются из библиотеки.

Справа от настроек — предпросмотр одного кадра результата (тот же граф, что и при экспорте).
Положение кадра можно двигать мышью: выберите, какой фрагмент двигать, и тяните по предпросмотру.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.core.ad_templates import AdTemplateError, AdTemplateStore
from ai_video_editor.core.export import ASPECTS, CODECS, FPS_OPTIONS, SHORT_SIDES, ExportSettings
from ai_video_editor.core.media import MediaError, probe
from ai_video_editor.core.resources import limited
from ai_video_editor.core.split_screen import (
    DURATION_MODES,
    FOCUS,
    LAYOUTS,
    MAX_ZOOM,
    MIN_CELL_SECONDS,
    MIN_RATIO,
    MAX_RATIO,
    SplitError,
    SplitSource,
    default_layout,
    render_preview,
    render_split,
    shift_pan,
    validate,
)
from ai_video_editor.ui.ad_choice import AdChoice
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

LAYOUT_TITLES = {"top_bottom": "Друг над другом", "left_right": "Рядом"}
FOCUS_TITLES = {"center": "по центру", "left": "слева", "right": "справа", "top": "сверху", "bottom": "снизу"}
RATIO_TITLES = {0.5: "50 / 50", 0.6: "60 / 40", 0.7: "70 / 30", 0.4: "40 / 60", 0.3: "30 / 70"}
DURATION_TITLES = {
    "shortest": "По короткому фрагменту",
    "longest": "По длинному (короткий зацикливается)",
    "custom": "Своя длительность",
}
PREVIEW_HEIGHT = 360


def _default_output_folder() -> str:
    movies = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
    return movies or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.HomeLocation)


class _SourceSlot(QGroupBox):
    """Один фрагмент: файл, отрезок, кадр, увеличение, положение, громкость и звук."""

    def __init__(self, title: str, page: "SplitPage") -> None:
        super().__init__(title)
        self.page = page
        self.combo = QComboBox()
        self.combo.currentIndexChanged.connect(self._on_chosen)
        self.start = QDoubleSpinBox()
        self.start.setRange(0, 86400)
        self.start.setDecimals(2)
        self.start.setSuffix(" с")
        self.end = QDoubleSpinBox()
        self.end.setRange(0.1, 86400)
        self.end.setDecimals(2)
        self.end.setSuffix(" с")
        self.focus = QComboBox()
        for key in FOCUS:
            self.focus.addItem(FOCUS_TITLES[key], key)
        self.zoom = QDoubleSpinBox()
        self.zoom.setRange(1.0, MAX_ZOOM)
        self.zoom.setSingleStep(0.1)
        self.zoom.setDecimals(2)
        self.zoom.setValue(1.0)
        self.zoom.setSuffix(" ×")
        self.manual_pan = QCheckBox("Положение вручную")
        self.manual_pan.toggled.connect(self._on_pan_mode)
        self.pan_x = QSlider(Qt.Orientation.Horizontal)
        self.pan_y = QSlider(Qt.Orientation.Horizontal)
        for slider in (self.pan_x, self.pan_y):
            slider.setRange(0, 100)
            slider.setValue(50)
            slider.setEnabled(False)
            slider.valueChanged.connect(self.page.schedule_preview_refresh)
        self.volume = QSpinBox()
        self.volume.setRange(0, 200)
        self.volume.setValue(100)
        self.volume.setSuffix(" %")
        self.mute = QCheckBox("Без звука")
        self.duration_label = QLabel("")
        self.duration_label.setObjectName("hint")

        grid = QGridLayout(self)
        grid.addWidget(QLabel("Файл:"), 0, 0)
        grid.addWidget(self.combo, 0, 1, 1, 3)
        grid.addWidget(QLabel("Начало:"), 1, 0)
        grid.addWidget(self.start, 1, 1)
        grid.addWidget(QLabel("Конец:"), 1, 2)
        grid.addWidget(self.end, 1, 3)
        grid.addWidget(QLabel("Кадр:"), 2, 0)
        grid.addWidget(self.focus, 2, 1)
        grid.addWidget(QLabel("Увеличение:"), 2, 2)
        grid.addWidget(self.zoom, 2, 3)
        grid.addWidget(self.manual_pan, 3, 0, 1, 2)
        grid.addWidget(QLabel("Гориз.:"), 4, 0)
        grid.addWidget(self.pan_x, 4, 1, 1, 3)
        grid.addWidget(QLabel("Верт.:"), 5, 0)
        grid.addWidget(self.pan_y, 5, 1, 1, 3)
        grid.addWidget(QLabel("Громкость:"), 6, 0)
        grid.addWidget(self.volume, 6, 1)
        grid.addWidget(self.mute, 6, 2, 1, 2)
        grid.addWidget(self.duration_label, 7, 0, 1, 4)

    def _on_pan_mode(self, manual: bool) -> None:
        self.pan_x.setEnabled(manual)
        self.pan_y.setEnabled(manual)
        self.page.schedule_preview_refresh()

    def _on_chosen(self, _index: int) -> None:
        item = self.combo.currentData()
        if item is None:
            return
        duration = float(item[1])
        self.start.setValue(0.0)
        self.end.setValue(duration)
        self.duration_label.setText(f"Длительность файла: {duration:.1f} с")
        self.page.schedule_preview_refresh()

    def selected(self) -> tuple[str, float, bool] | None:
        data = self.combo.currentData()
        if data is None:
            return None
        return str(data[0]), float(data[1]), bool(data[2])

    def source(self) -> SplitSource | None:
        chosen = self.selected()
        if chosen is None:
            return None
        path, _duration, has_audio = chosen
        pan_x = self.pan_x.value() / 100 if self.manual_pan.isChecked() else None
        pan_y = self.pan_y.value() / 100 if self.manual_pan.isChecked() else None
        return SplitSource(
            path=path,
            start=self.start.value(),
            end=self.end.value(),
            has_audio=has_audio,
            focus=self.focus.currentData(),
            zoom=self.zoom.value(),
            pan_x=pan_x,
            pan_y=pan_y,
            volume=self.volume.value() / 100,
            muted=self.mute.isChecked(),
        )

    def drag_pan(self, dx: float, dy: float) -> None:
        """Сдвиг положения мышью: доли от размера предпросмотра."""
        if not self.manual_pan.isChecked():
            self.manual_pan.setChecked(True)
        # Тянем картинку за собой: движение вправо показывает левую часть.
        self.pan_x.setValue(round(shift_pan(self.pan_x.value() / 100, -dx) * 100))
        self.pan_y.setValue(round(shift_pan(self.pan_y.value() / 100, -dy) * 100))

    def refill(self, items: list[tuple[str, float, bool, str]]) -> None:
        current = self.combo.currentData()
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItem("— выберите файл —", None)
        for path, duration, has_audio, name in items:
            self.combo.addItem(name, (path, duration, has_audio))
        index = self.combo.findData(current)
        self.combo.setCurrentIndex(max(0, index))
        self.combo.blockSignals(False)


class _PreviewLabel(QLabel):
    """Предпросмотр, который можно тянуть мышью. Сообщает смещение в долях размера."""

    def __init__(self, page: "SplitPage") -> None:
        super().__init__("Нажмите «Обновить предпросмотр»")
        self.page = page
        self._last = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(PREVIEW_HEIGHT)
        self.setObjectName("hint")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def mousePressEvent(self, event) -> None:  # noqa: N802 — имя из Qt
        self._last = event.position()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._last is None or self.width() == 0 or self.height() == 0:
            return
        now = event.position()
        dx = (now.x() - self._last.x()) / self.width()
        dy = (now.y() - self._last.y()) / self.height()
        self._last = now
        self.page.drag_preview(dx, dy)

    def mouseReleaseEvent(self, _event) -> None:  # noqa: N802
        self._last = None


class SplitPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self._worker: TaskWorker | None = None
        self._preview_worker: TaskWorker | None = None
        self._preview_request = 0

        self.first = _SourceSlot("Верхний или левый кадр", self)
        self.second = _SourceSlot("Нижний или правый кадр", self)

        self.layout_combo = QComboBox()
        for key in LAYOUTS:
            self.layout_combo.addItem(LAYOUT_TITLES[key], key)
        self.layout_combo.currentIndexChanged.connect(self.schedule_preview_refresh)

        self.ratio_combo = QComboBox()
        for value, title in RATIO_TITLES.items():
            self.ratio_combo.addItem(f"{title} (доля первого кадра)", value)
        self.ratio_combo.addItem("Своё соотношение", "custom")
        self.ratio_combo.setCurrentIndex(self.ratio_combo.findData(0.5))
        self.ratio_combo.currentIndexChanged.connect(self._on_ratio_changed)
        self.ratio_custom = QSpinBox()
        self.ratio_custom.setRange(int(MIN_RATIO * 100), int(MAX_RATIO * 100))
        self.ratio_custom.setValue(50)
        self.ratio_custom.setSuffix(" % первый кадр")
        self.ratio_custom.setEnabled(False)
        self.ratio_custom.valueChanged.connect(self.schedule_preview_refresh)

        self.duration_combo = QComboBox()
        for key in DURATION_MODES:
            self.duration_combo.addItem(DURATION_TITLES[key], key)
        self.duration_combo.currentIndexChanged.connect(self._on_duration_changed)
        self.duration_custom = QDoubleSpinBox()
        self.duration_custom.setRange(MIN_CELL_SECONDS, 86400)
        self.duration_custom.setDecimals(2)
        self.duration_custom.setValue(10.0)
        self.duration_custom.setSuffix(" с")
        self.duration_custom.setEnabled(False)
        self.duration_custom.valueChanged.connect(self.schedule_preview_refresh)

        self.audio_combo = QComboBox()
        self.audio_combo.addItem("Звук из первого кадра", 0)
        self.audio_combo.addItem("Звук из второго кадра", 1)
        self.audio_combo.currentIndexChanged.connect(self.schedule_preview_refresh)
        self.aspect = QComboBox()
        for key in ASPECTS:
            self.aspect.addItem(key, key)
        self.aspect.currentIndexChanged.connect(self._on_aspect)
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
        self._on_aspect()

        self.ad = AdChoice(AdTemplateStore(ctx.db))
        self.ad.combo.currentIndexChanged.connect(self.schedule_preview_refresh)
        self.folder_edit = QLineEdit(_default_output_folder())
        self.folder_btn = QPushButton("Папка…")
        self.folder_btn.clicked.connect(self._pick_folder)
        self.refresh_btn = QPushButton("Обновить список из библиотеки")
        self.refresh_btn.clicked.connect(self.refresh_sources)
        self.export_btn = QPushButton("Создать Split Screen")
        self.export_btn.setObjectName("primary")
        self.export_btn.clicked.connect(self.start_export)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(lambda: self._worker and self._worker.request_cancel())
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        self.preview_btn = QPushButton("Обновить предпросмотр")
        self.preview_btn.clicked.connect(self.refresh_preview)
        self.drag_first = QRadioButton("Двигать верхний/левый")
        self.drag_second = QRadioButton("Двигать нижний/правый")
        self.drag_first.setChecked(True)
        self.preview = _PreviewLabel(self)
        self.preview_status = QLabel("")
        self.preview_status.setObjectName("hint")
        self.preview_status.setWordWrap(True)
        self._preview_pending = False

        sources = QVBoxLayout()  # источники друг под другом: иначе две ячейки задают ширину всей странице
        sources.addWidget(self.first)
        sources.addWidget(self.second)

        settings_box = QGroupBox("Раскладка и формат")
        grid = QGridLayout(settings_box)
        grid.addWidget(QLabel("Раскладка"), 0, 0)
        grid.addWidget(self.layout_combo, 0, 1)
        grid.addWidget(QLabel("Звук"), 0, 2)
        grid.addWidget(self.audio_combo, 0, 3)
        grid.addWidget(QLabel("Соотношение"), 1, 0)
        grid.addWidget(self.ratio_combo, 1, 1)
        grid.addWidget(self.ratio_custom, 1, 2, 1, 2)
        grid.addWidget(QLabel("Длительность"), 2, 0)
        grid.addWidget(self.duration_combo, 2, 1)
        grid.addWidget(self.duration_custom, 2, 2, 1, 2)
        grid.addWidget(QLabel("Формат"), 3, 0)
        grid.addWidget(self.aspect, 3, 1)
        grid.addWidget(QLabel("Разрешение"), 3, 2)
        grid.addWidget(self.short_side, 3, 3)
        grid.addWidget(QLabel("Кадров/с"), 4, 0)
        grid.addWidget(self.fps, 4, 1)
        grid.addWidget(QLabel("Кодек"), 4, 2)
        grid.addWidget(self.codec, 4, 3)
        grid.addWidget(QLabel("Папка"), 5, 0)
        grid.addWidget(self.folder_edit, 5, 1, 1, 2)
        grid.addWidget(self.folder_btn, 5, 3)
        grid.addWidget(self.ad, 6, 0, 1, 4)

        preview_box = QGroupBox("Предпросмотр")
        pv = QVBoxLayout(preview_box)
        pv.addWidget(self.preview, 1)
        pick = FlowBox()  # переносится на новую строку, а не растягивает страницу
        pick.addWidget(self.drag_first)
        pick.addWidget(self.drag_second)
        pick.addWidget(self.preview_btn)
        pv.addWidget(pick)
        pv.addWidget(self.preview_status)

        actions = FlowBox()
        actions.addWidget(self.export_btn)
        actions.addWidget(self.cancel_btn)
        actions.addWidget(self.progress, 1)

        title = QLabel("Сплит-экран")
        title.setObjectName("title")
        hint = QLabel("Два фрагмента из библиотеки в одном кадре 9:16 или 16:9. "
                      "Готовый ролик попадает в библиотеку как готовый ролик.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        left = QVBoxLayout()
        left.addLayout(sources, 1)
        left.addWidget(settings_box)
        left.addWidget(self.refresh_btn, 0, Qt.AlignmentFlag.AlignLeft)

        body = QHBoxLayout()
        body.addLayout(left, 1)
        body.addWidget(preview_box, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addLayout(body, 1)
        layout.addWidget(actions)
        layout.addWidget(self.status)

        self.refresh_sources()

    # --- состояние формы -------------------------------------------------

    def _on_aspect(self, *_args) -> None:
        aspect = self.aspect.currentData()
        self.layout_combo.setCurrentIndex(self.layout_combo.findData(default_layout(aspect)))

    def _on_ratio_changed(self, _index: int) -> None:
        self.ratio_custom.setEnabled(self.ratio_combo.currentData() == "custom")
        self.schedule_preview_refresh()

    def _on_duration_changed(self, _index: int) -> None:
        self.duration_custom.setEnabled(self.duration_combo.currentData() == "custom")
        self.schedule_preview_refresh()

    def _ratio(self) -> float:
        value = self.ratio_combo.currentData()
        if value == "custom":
            return self.ratio_custom.value() / 100
        return float(value)

    def _duration(self) -> tuple[str, float | None]:
        mode = self.duration_combo.currentData()
        return mode, (self.duration_custom.value() if mode == "custom" else None)

    def _settings(self) -> ExportSettings:
        return ExportSettings(
            aspect=self.aspect.currentData(),
            short_side=int(self.short_side.currentData()),
            fps=int(self.fps.currentData()),
            codec=self.codec.currentData(),
        )

    def _sources(self) -> tuple[SplitSource, SplitSource] | None:
        first, second = self.first.source(), self.second.source()
        if first is None or second is None:
            return None
        return first, second

    def refresh_sources(self) -> None:
        items = []
        for lib in self.ctx.db.list_library():
            if lib.kind != "video":
                continue
            items.append((lib.path, lib.duration, lib.has_audio, f"{lib.name} ({lib.duration:.1f} с)"))
        self.first.refill(items)
        self.second.refill(items)

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Папка для экспорта", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)

    def _output_path(self) -> Path:
        base = "split_screen"
        folder = Path(self.folder_edit.text().strip() or ".")
        candidate = folder / f"{base}.mp4"
        n = 2
        while candidate.exists():
            candidate = folder / f"{base} ({n}).mp4"
            n += 1
        return candidate

    # --- предпросмотр ----------------------------------------------------

    def schedule_preview_refresh(self, *_args) -> None:
        """Изменения настроек помечают предпросмотр как устаревший; кадр строится по кнопке."""
        if self._sources() is not None and self._preview_worker is None:
            self.preview_status.setText("Настройки изменились — обновите предпросмотр.")

    def drag_preview(self, dx: float, dy: float) -> None:
        slot = self.first if self.drag_first.isChecked() else self.second
        slot.drag_pan(dx, dy)
        self.refresh_preview()

    def refresh_preview(self) -> None:
        sources = self._sources()
        if sources is None:
            self.preview_status.setText("Выберите два видео из библиотеки.")
            return
        if not self.ctx.tools_ready:
            self.preview_status.setText("Не найден ffmpeg — предпросмотр недоступен.")
            return
        if self._preview_worker is not None:
            # Уже строится кадр: запомним, что нужен новый, и построим его после текущего.
            self._preview_pending = True
            return
        settings = self._settings()
        layout = self.layout_combo.currentData()
        audio_index = int(self.audio_combo.currentData())
        ratio = self._ratio()
        mode, custom = self._duration()
        ffmpeg = self.ctx.ffmpeg
        out = self.ctx.thumbs_dir / "split_preview.png"
        try:
            template = self.ad.template()
        except AdTemplateError as exc:
            self.preview_status.setText(str(exc))
            return
        text_dir = self.ctx.thumbs_dir / "ad_text"

        def job(report, cancel):
            return render_preview(list(sources), layout, settings, out, ffmpeg, at=0.0, ratio=ratio,
                                  duration_mode=mode, custom_duration=custom, audio_index=audio_index,
                                  overlay=template, text_dir=text_dir)

        self._preview_request += 1
        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.succeeded.connect(self._on_preview_ready)
        worker.failed.connect(lambda msg: self.preview_status.setText(f"Предпросмотр не построен: {msg}"))
        worker.finished.connect(self._on_preview_finished)
        self._preview_worker = worker
        self.preview_status.setText("Строю кадр…")
        worker.start()

    def _on_preview_ready(self, path) -> None:
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            self.preview_status.setText("Кадр не удалось загрузить.")
            return
        self.preview.setPixmap(pixmap.scaledToHeight(PREVIEW_HEIGHT, Qt.TransformationMode.SmoothTransformation))
        self.preview_status.setText("Кадр обновлён. Тяните кадр мышью, чтобы сдвинуть положение.")

    def _on_preview_finished(self) -> None:
        self._preview_worker = None
        if self._preview_pending:
            self._preview_pending = False
            self.refresh_preview()

    # --- экспорт ----------------------------------------------------------

    def start_export(self) -> None:
        if self._worker is not None:
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Сплит-экран", "Не найден ffmpeg или ffprobe.")
            return
        sources = self._sources()
        if sources is None:
            QMessageBox.information(self, "Сплит-экран", "Выберите два видео из библиотеки.")
            return
        first, second = sources
        settings = self._settings()
        encoder = self.ctx.encoder_for(settings.codec)
        if encoder is None:
            QMessageBox.warning(self, "Сплит-экран", "Нет работающего энкодера для выбранного кодека.")
            return
        folder = Path(self.folder_edit.text().strip() or ".")
        if not folder.is_dir():
            QMessageBox.warning(self, "Сплит-экран", f"Папка не существует:\n{folder}")
            return
        try:
            # Проверяем параметры заранее, чтобы ошибка не появилась в середине кодирования.
            validate([first, second], self.layout_combo.currentData(), int(self.audio_combo.currentData()),
                     self._ratio(), *self._duration())
        except SplitError as exc:
            QMessageBox.warning(self, "Сплит-экран", str(exc))
            return
        output = self._output_path()
        layout = self.layout_combo.currentData()
        audio_index = int(self.audio_combo.currentData())
        ratio = self._ratio()
        mode, custom = self._duration()
        ffmpeg, ffprobe = self.ctx.ffmpeg, self.ctx.ffprobe
        threads = self.ctx.governor.threads()
        try:
            template = self.ad.template()
        except AdTemplateError as exc:
            QMessageBox.warning(self, "Сплит-экран", str(exc))
            return
        text_dir = self.ctx.thumbs_dir / "ad_text"

        def job(report, cancel):
            return render_split([first, second], layout, settings, encoder, output, ffmpeg,
                                audio_index=audio_index,
                                on_progress=lambda fraction: report(fraction, "Split Screen"),
                                cancel=cancel, threads=threads, ratio=ratio,
                                duration_mode=mode, custom_duration=custom,
                                overlay=template, text_dir=text_dir)

        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.progress.connect(lambda fraction, _t: self.progress.setValue(int(fraction * 100)))
        worker.succeeded.connect(lambda path: self._on_done(Path(str(path)), ffprobe))
        worker.failed.connect(lambda msg: self.status.setText(f"Не удалось создать: {msg}"))
        worker.cancelled.connect(lambda: self.status.setText("Создание отменено"))
        worker.finished.connect(self._on_finished)
        self._worker = worker
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.cancel_btn.setVisible(True)
        self.export_btn.setEnabled(False)
        self.status.setText(f"Создание: {output.name}")
        worker.start()

    def _on_done(self, path: Path, ffprobe: str) -> None:
        try:
            info = probe(path, ffprobe)
            self.ctx.db.add_library_item(info, "clip", None, path.stat().st_size)
            self.status.setText(f"Готово: {path}. Добавлено в библиотеку.")
        except (MediaError, OSError):
            self.status.setText(f"Готово: {path}. В библиотеку не добавлен.")

    def _on_finished(self) -> None:
        self._worker = None
        self.progress.setVisible(False)
        self.cancel_btn.setVisible(False)
        self.export_btn.setEnabled(True)

    def shutdown(self) -> None:
        for worker in (self._worker, self._preview_worker):
            if worker is not None:
                worker.request_cancel()
                worker.wait(15000)
