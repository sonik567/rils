"""Split Screen: два видео в одном кадре. Источники выбираются из библиотеки."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import (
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
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.core.export import ASPECTS, CODECS, FPS_OPTIONS, SHORT_SIDES, ExportSettings
from ai_video_editor.core.media import MediaError, probe
from ai_video_editor.core.resources import limited
from ai_video_editor.core.split_screen import FOCUS, LAYOUTS, SplitSource, default_layout, render_split
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

LAYOUT_TITLES = {"top_bottom": "Друг над другом", "left_right": "Рядом"}
FOCUS_TITLES = {"center": "по центру", "left": "слева", "right": "справа", "top": "сверху", "bottom": "снизу"}


def _default_output_folder() -> str:
    movies = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
    return movies or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.HomeLocation)


class _SourceSlot(QGroupBox):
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
        grid.addWidget(self.focus, 2, 1, 1, 3)
        grid.addWidget(self.duration_label, 3, 0, 1, 4)

    def _on_chosen(self, _index: int) -> None:
        item = self.combo.currentData()
        if item is None:
            return
        duration = float(item[1])
        self.start.setValue(0.0)
        self.end.setValue(duration)
        self.duration_label.setText(f"Длительность файла: {duration:.1f} с")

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
        return SplitSource(path=path, start=self.start.value(), end=self.end.value(),
                           has_audio=has_audio, focus=self.focus.currentData())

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


class SplitPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self._worker: TaskWorker | None = None

        self.first = _SourceSlot("Верхний или левый кадр", self)
        self.second = _SourceSlot("Нижний или правый кадр", self)

        self.layout_combo = QComboBox()
        for key in LAYOUTS:
            self.layout_combo.addItem(LAYOUT_TITLES[key], key)
        self.audio_combo = QComboBox()
        self.audio_combo.addItem("Звук из первого кадра", 0)
        self.audio_combo.addItem("Звук из второго кадра", 1)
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

        sources = QHBoxLayout()
        sources.addWidget(self.first)
        sources.addWidget(self.second)

        settings_box = QGroupBox("Раскладка и формат")
        grid = QGridLayout(settings_box)
        grid.addWidget(QLabel("Раскладка"), 0, 0)
        grid.addWidget(self.layout_combo, 0, 1)
        grid.addWidget(QLabel("Звук"), 0, 2)
        grid.addWidget(self.audio_combo, 0, 3)
        grid.addWidget(QLabel("Формат"), 1, 0)
        grid.addWidget(self.aspect, 1, 1)
        grid.addWidget(QLabel("Разрешение"), 1, 2)
        grid.addWidget(self.short_side, 1, 3)
        grid.addWidget(QLabel("FPS"), 2, 0)
        grid.addWidget(self.fps, 2, 1)
        grid.addWidget(QLabel("Кодек"), 2, 2)
        grid.addWidget(self.codec, 2, 3)
        grid.addWidget(QLabel("Папка"), 3, 0)
        grid.addWidget(self.folder_edit, 3, 1, 1, 2)
        grid.addWidget(self.folder_btn, 3, 3)

        actions = QHBoxLayout()
        actions.addWidget(self.export_btn)
        actions.addWidget(self.cancel_btn)
        actions.addWidget(self.progress, 1)

        title = QLabel("Split Screen")
        title.setObjectName("title")
        hint = QLabel("Два фрагмента из библиотеки в одном кадре 9:16 или 16:9. Готовый ролик попадает в библиотеку как готовый ролик.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addLayout(sources, 1)
        layout.addWidget(settings_box)
        layout.addWidget(self.refresh_btn, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addLayout(actions)
        layout.addWidget(self.status)

        self.refresh_sources()

    def refresh_sources(self) -> None:
        items = []
        for lib in self.ctx.db.list_library():
            if lib.kind != "video":
                continue
            items.append((lib.path, lib.duration, lib.has_audio, f"{lib.name} ({lib.duration:.1f} с)"))
        self.first.refill(items)
        self.second.refill(items)

    def _on_aspect(self, *_args) -> None:
        aspect = self.aspect.currentData()
        self.layout_combo.setCurrentIndex(self.layout_combo.findData(default_layout(aspect)))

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

    def start_export(self) -> None:
        if self._worker is not None:
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Split Screen", "Не найден ffmpeg или ffprobe.")
            return
        first, second = self.first.source(), self.second.source()
        if first is None or second is None:
            QMessageBox.information(self, "Split Screen", "Выберите два видео из библиотеки.")
            return
        settings = ExportSettings(
            aspect=self.aspect.currentData(),
            short_side=int(self.short_side.currentData()),
            fps=int(self.fps.currentData()),
            codec=self.codec.currentData(),
        )
        encoder = self.ctx.encoder_for(settings.codec)
        if encoder is None:
            QMessageBox.warning(self, "Split Screen", "Нет работающего энкодера для выбранного кодека.")
            return
        folder = Path(self.folder_edit.text().strip() or ".")
        if not folder.is_dir():
            QMessageBox.warning(self, "Split Screen", f"Папка не существует:\n{folder}")
            return
        output = self._output_path()
        layout = self.layout_combo.currentData()
        audio_index = int(self.audio_combo.currentData())
        ffmpeg, ffprobe = self.ctx.ffmpeg, self.ctx.ffprobe
        threads = self.ctx.governor.threads()

        def job(report, cancel):
            return render_split([first, second], layout, settings, encoder, output, ffmpeg,
                                audio_index=audio_index,
                                on_progress=lambda fraction: report(fraction, "Split Screen"),
                                cancel=cancel, threads=threads)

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
        if self._worker is not None:
            self._worker.request_cancel()
            self._worker.wait(15000)
