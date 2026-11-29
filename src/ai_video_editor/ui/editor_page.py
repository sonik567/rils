"""Редактор: монтаж из фрагментов разных файлов с предпросмотром, обрезкой, разрезом и экспортом.

Работа идёт с моделью core.timeline.Timeline. Экспорт использует core.export.export,
то же, что и страница «Создание видео». Готовый ролик регистрируется в библиотеке.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QStandardPaths, QUrl, Qt
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.ui.more_button import more_button
from ai_video_editor.core.export import ASPECTS, CODECS, FPS_OPTIONS, SHORT_SIDES, ExportSettings, export
from ai_video_editor.core.formatting import format_duration
from ai_video_editor.core.media import MediaError, probe
from ai_video_editor.app_platform.paths import cache_dir
from ai_video_editor.core.ad_templates import AdTemplateError, AdTemplateStore
from ai_video_editor.core.clips import render_subtitled
from ai_video_editor.core.overlay import OverlayError, make_finisher
from ai_video_editor.core.resources import limited
from ai_video_editor.core.silence import cut_items_for_item
from ai_video_editor.core.timeline_subtitles import timeline_words
from ai_video_editor.ui.ad_choice import AdChoice
from ai_video_editor.ui.subtitle_panel import SubtitlePanel
from ai_video_editor.core.timeline import Timeline, TimelineError, TimelineHistory, TimelineItem
from ai_video_editor.ui.layer_editor import LayerEditor
from ai_video_editor.storage.db import LibraryItem
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

NEW_TIMELINE = -1
FRAMING_TITLES = (
    ("center", "Центр кадра"),
    ("left", "Слева"),
    ("right", "Справа"),
    ("top", "Сверху"),
    ("bottom", "Снизу"),
    ("face", "По лицу (авто)"),
)


def _face_crop_paths(timeline, aspect: str, report, cancel) -> dict[int, dict]:
    """Кривые отслеживания лица для фрагментов с режимом «По лицу». Без лица кадр остаётся по центру."""
    from ai_video_editor.engine.reframe import build_crop_path

    paths: dict[int, dict] = {}
    targets = [(i, it) for i, it in enumerate(timeline.items) if it.framing == "face" and it.kind == "video"]
    for n, (index, item) in enumerate(targets, start=1):
        if cancel is not None and cancel.is_set():
            from ai_video_editor.core.process import Cancelled

            raise Cancelled()
        report(0.02 + 0.1 * n / max(1, len(targets)), f"Поиск лица: фрагмент {index + 1}")
        crop = build_crop_path(Path(item.path), item.start, item.end, aspect=aspect)
        if crop:
            paths[index] = crop
    return paths


def _default_output_folder() -> str:
    movies = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
    return movies or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.HomeLocation)


class EditorPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.timeline = Timeline()
        self.timeline_id: int | None = None
        self.history = TimelineHistory()
        self._dirty = False
        self._export_worker: TaskWorker | None = None
        self._silence_worker: TaskWorker | None = None
        self._refreshing = False
        self._playing = False
        self._play_index = 0
        self._pending_seek_ms: int | None = None
        self._playhead_time: float = 0.0
        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._player.positionChanged.connect(self._on_position)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.playbackStateChanged.connect(self._on_playback_state)

        # Выбор монтажа
        self.timeline_combo = QComboBox()
        self.timeline_combo.currentIndexChanged.connect(self._on_timeline_chosen)
        self.name_edit = QLineEdit("Новый монтаж")
        self.name_edit.textEdited.connect(lambda *_: self._mark_dirty())
        self.save_btn = QPushButton("Сохранить")
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(self.save_timeline)
        # Отмена, повтор и удаление монтажа — в одном меню, чтобы строка не разрасталась.
        self.timeline_more = more_button([
            ("↶ Отменить", self.undo),
            ("↷ Повторить", self.redo),
            None,
            ("Удалить монтаж", self.delete_timeline),
        ])
        self.undo_btn = self.timeline_more.action_map["↶ Отменить"]
        self.redo_btn = self.timeline_more.action_map["↷ Повторить"]
        self.delete_btn = self.timeline_more.action_map["Удалить монтаж"]
        top = QHBoxLayout()
        top.addWidget(QLabel("Монтаж:"))
        top.addWidget(self.timeline_combo, 1)
        top.addWidget(self.name_edit, 1)
        top.addWidget(self.save_btn)
        top.addWidget(self.timeline_more)

        # Источники из библиотеки
        self.sources = QListWidget()
        self.sources.setObjectName("sources")
        self.sources.setMinimumWidth(180)
        self.sources.setMaximumWidth(260)
        self.add_source_btn = QPushButton("Добавить в конец")
        self.add_source_btn.setObjectName("primary")
        self.add_source_btn.clicked.connect(self.append_source)
        self.sources_more = more_button([("Обновить список", self.refresh_sources)])
        self.refresh_sources_btn = self.sources_more.action_map["Обновить список"]
        source_row = QHBoxLayout()
        source_row.addWidget(self.add_source_btn, 1)
        source_row.addWidget(self.sources_more)
        left = QVBoxLayout()
        left.addWidget(QLabel("Материалы библиотеки"))
        left.addWidget(self.sources, 1)
        left.addLayout(source_row)

        # Предпросмотр
        self.video = QVideoWidget()
        self.video.setMinimumSize(240, 140)
        self._player.setVideoOutput(self.video)
        self.playhead_label = QLabel("00:00.0 / 00:00.0")
        self.play_btn = QPushButton("▶ Воспроизвести")
        self.play_btn.clicked.connect(self.toggle_play)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderReleased.connect(self._seek_from_slider)
        preview_row = QHBoxLayout()
        preview_row.addWidget(self.play_btn)
        preview_row.addWidget(self.slider, 1)
        preview_row.addWidget(self.playhead_label)
        center = QVBoxLayout()
        center.addWidget(self.video, 1)
        center.addLayout(preview_row)

        # Фрагменты монтажа
        self.items = QListWidget()
        self.items.setObjectName("timeline")
        self.items.currentRowChanged.connect(lambda *_: self._update_buttons())
        self.items.itemDoubleClicked.connect(lambda _i: self._seek_to_item_start())
        self.total_label = QLabel("")
        self.total_label.setObjectName("hint")
        self.set_start_btn = QPushButton("Начало = курсор")
        self.set_start_btn.clicked.connect(self.set_start_at_playhead)
        self.set_end_btn = QPushButton("Конец = курсор")
        self.set_end_btn.clicked.connect(self.set_end_at_playhead)
        self.split_btn = QPushButton("Разрезать в курсоре")
        self.split_btn.clicked.connect(self.split_at_playhead)
        self.delete_item_btn = QPushButton("Удалить фрагмент")
        self.delete_item_btn.setObjectName("danger")
        self.delete_item_btn.clicked.connect(self.delete_selected)
        self.framing = QComboBox()
        for key, title in FRAMING_TITLES:
            self.framing.addItem(title, key)
        self.framing.currentIndexChanged.connect(self._on_framing_changed)
        self.framing_label = QLabel("Кадр:")
        # Редкие действия над фрагментом: паузы и перестановка — в «Ещё».
        self.fragment_more = more_button([
            ("Убрать паузы из фрагмента", self.remove_pauses),
            None,
            ("Выше", lambda: self.move_selected(-1)),
            ("Ниже", lambda: self.move_selected(1)),
        ])
        self.cut_silence_btn = self.fragment_more.action_map["Убрать паузы из фрагмента"]
        self.up_btn = self.fragment_more.action_map["Выше"]
        self.down_btn = self.fragment_more.action_map["Ниже"]
        edit_grid = QGridLayout()
        edit_grid.addWidget(self.set_start_btn, 0, 0)
        edit_grid.addWidget(self.set_end_btn, 0, 1)
        edit_grid.addWidget(self.split_btn, 1, 0)
        edit_grid.addWidget(self.delete_item_btn, 1, 1)
        edit_grid.addWidget(self.fragment_more, 2, 0)
        edit_grid.addWidget(self.framing_label, 2, 1)
        edit_grid.addWidget(self.framing, 3, 0, 1, 2)
        right = QVBoxLayout()
        right.addWidget(QLabel("Фрагменты (двойной клик — к началу)"))
        right.addWidget(self.items, 1)
        right.addWidget(self.total_label)
        right.addLayout(edit_grid)
        self.layer_editor = LayerEditor()
        self.layer_editor.changed.connect(self._on_layers_changed)
        overlay_box = QGroupBox("Слои поверх монтажа (время — по общей шкале монтажа)")
        overlay_layout = QVBoxLayout(overlay_box)
        overlay_layout.addWidget(self.layer_editor)
        self.overlay_hint = QLabel("Слой без файла (или с ошибкой) не сохраняется, пока не исправлен.")
        self.overlay_hint.setObjectName("hint")
        overlay_layout.addWidget(self.overlay_hint)
        right.addWidget(overlay_box, 1)

        # Экспорт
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
        self.folder_edit = QLineEdit(_default_output_folder())
        self.folder_btn = QPushButton("Папка…")
        self.folder_btn.clicked.connect(self._pick_folder)
        self.ad = AdChoice(AdTemplateStore(self.ctx.db))
        self.export_btn = QPushButton("Экспортировать монтаж")
        self.export_btn.setObjectName("primary")
        self.export_btn.clicked.connect(self.start_export)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel_export)
        self.export_progress = QProgressBar()
        self.export_progress.setVisible(False)
        self.export_status = QLabel("")
        self.export_status.setObjectName("hint")
        export_grid = QGridLayout()
        export_grid.addWidget(QLabel("Формат"), 0, 0)
        export_grid.addWidget(self.aspect, 0, 1)
        export_grid.addWidget(QLabel("Разрешение"), 0, 2)
        export_grid.addWidget(self.short_side, 0, 3)
        export_grid.addWidget(QLabel("Кадров/с"), 1, 0)
        export_grid.addWidget(self.fps, 1, 1)
        export_grid.addWidget(QLabel("Кодек"), 1, 2)
        export_grid.addWidget(self.codec, 1, 3)
        export_grid.addWidget(QLabel("Папка"), 2, 0)
        export_grid.addWidget(self.folder_edit, 2, 1, 1, 2)
        export_grid.addWidget(self.folder_btn, 2, 3)
        export_grid.addWidget(self.ad, 3, 0, 1, 4)
        self.subtitle_panel = SubtitlePanel()
        export_row = FlowBox()
        export_row.addWidget(self.export_btn)
        export_row.addWidget(self.cancel_btn)
        export_row.addWidget(self.export_progress, 1)

        body = QHBoxLayout()
        body.addLayout(left)
        body.addLayout(center, 3)
        body.addLayout(right, 2)

        title = QLabel("Редактор")
        title.setObjectName("title")
        hint = QLabel("Соберите ролик из фрагментов разных файлов: разрезайте, обрезайте, меняйте порядок. Монтаж сохраняется в базе.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addLayout(top)
        layout.addLayout(body, 1)
        layout.addLayout(export_grid)
        layout.addWidget(self.subtitle_panel)
        layout.addWidget(export_row)
        layout.addWidget(self.export_status)

        self.refresh_timelines()
        self.refresh_sources()
        self._refresh_items()

    # Монтажи

    def refresh_timelines(self) -> None:
        self.timeline_combo.blockSignals(True)
        self.timeline_combo.clear()
        self.timeline_combo.addItem("— новый монтаж —", NEW_TIMELINE)
        for tid, name, _updated in self.ctx.db.list_timelines():
            self.timeline_combo.addItem(name, tid)
        index = self.timeline_combo.findData(self.timeline_id if self.timeline_id is not None else NEW_TIMELINE)
        self.timeline_combo.setCurrentIndex(max(0, index))
        self.timeline_combo.blockSignals(False)
        self.delete_btn.setEnabled(self.timeline_id is not None)

    def _on_timeline_chosen(self, index: int) -> None:
        tid = self.timeline_combo.itemData(index)
        if self._dirty and not self._confirm_discard():
            self.refresh_timelines()
            return
        self._player.stop()
        if tid == NEW_TIMELINE or tid is None:
            self.timeline = Timeline()
            self.timeline_id = None
            self.name_edit.setText("Новый монтаж")
            self._reset_history()
        else:
            stored = self.ctx.db.get_timeline(int(tid))
            if stored is None:
                return
            name, data = stored
            try:
                self.timeline = Timeline.from_json(data)
            except TimelineError as exc:
                QMessageBox.warning(self, "Монтаж", str(exc))
                self.refresh_timelines()
                return
            self.timeline_id = int(tid)
            self.name_edit.setText(name)
            self._reset_history()
        self._dirty = False
        self.delete_btn.setEnabled(self.timeline_id is not None)
        self._refresh_items()

    def _checkpoint(self) -> None:
        """Запоминает монтаж до правки, чтобы её можно было отменить."""
        self.history.checkpoint(self.timeline)
        self._update_history_buttons()

    def _reset_history(self) -> None:
        self.history.clear()
        self.layer_editor.set_layers(self.timeline.overlays)
        self._update_history_buttons()

    def _update_history_buttons(self) -> None:
        self.undo_btn.setEnabled(self.history.can_undo())
        self.redo_btn.setEnabled(self.history.can_redo())

    def undo(self) -> None:
        self._apply_history(self.history.undo(self.timeline))

    def redo(self) -> None:
        self._apply_history(self.history.redo(self.timeline))

    def _apply_history(self, restored: Timeline | None) -> None:
        if restored is None:
            return
        self._player.stop()
        self.timeline = restored
        self._mark_dirty()
        self.layer_editor.set_layers(self.timeline.overlays)
        self._refresh_items(select=min(self._selected() or 0, len(self.timeline.items) - 1) if self.timeline.items else None)

    def _on_layers_changed(self) -> None:
        """Слои из редактора попадают в монтаж, только если проходят проверку."""
        valid = []
        for layer in self.layer_editor.layers():
            try:
                layer.validate()
            except OverlayError:
                continue
            valid.append(layer)
        if valid == self.timeline.overlays:
            return
        self._checkpoint()
        self.timeline.overlays = valid
        self._mark_dirty()

    def _confirm_discard(self) -> bool:
        answer = QMessageBox.question(self, "Несохранённые изменения",
                                      "Монтаж изменён и не сохранён. Переключиться без сохранения?")
        return answer == QMessageBox.StandardButton.Yes

    def _mark_dirty(self) -> None:
        self._dirty = True

    def save_timeline(self) -> bool:
        if not self.timeline.items:
            QMessageBox.information(self, "Сохранение", "В монтаже нет фрагментов.")
            return False
        name = self.name_edit.text().strip() or "Монтаж"
        self.timeline_id = self.ctx.db.save_timeline(name, self.timeline.to_json(), self.timeline_id)
        self._dirty = False
        self.refresh_timelines()
        return True

    def delete_timeline(self) -> None:
        if self.timeline_id is None:
            return
        answer = QMessageBox.question(self, "Удалить монтаж",
                                      "Удалить сохранённый монтаж? Исходные файлы и готовые ролики останутся.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._player.stop()
        self.ctx.db.delete_timeline(self.timeline_id)
        self.timeline = Timeline()
        self.timeline_id = None
        self._dirty = False
        self.name_edit.setText("Новый монтаж")
        self._reset_history()
        self.refresh_timelines()
        self._refresh_items()

    # Источники

    def refresh_sources(self) -> None:
        self.sources.clear()
        for item in self.ctx.db.list_library():
            if item.kind not in ("video", "image", "audio"):
                continue
            entry = QListWidgetItem(f"{item.name}\n{format_duration(item.duration)}  ·  {item.category}")
            entry.setData(Qt.ItemDataRole.UserRole, item.id)
            self.sources.addItem(entry)

    def add_library_item(self, item_id: int) -> None:
        """Вызывается из библиотеки: добавляет материал в конец монтажа."""
        item = self.ctx.db.get_library_item(item_id)
        if item is None:
            return
        self._append(item)

    def append_source(self) -> None:
        current = self.sources.currentItem()
        if current is None:
            QMessageBox.information(self, "Добавление", "Выберите материал в списке слева.")
            return
        item = self.ctx.db.get_library_item(int(current.data(Qt.ItemDataRole.UserRole)))
        if item is not None:
            self._append(item)

    def _append(self, lib: LibraryItem) -> None:
        if not Path(lib.path).exists():
            QMessageBox.warning(self, "Файл не найден", f"Файл отсутствует на диске:\n{lib.path}")
            return
        kind = "image" if lib.kind == "image" else "video"
        duration = lib.duration if kind == "video" else 5.0
        if kind == "video" and duration <= 0:
            QMessageBox.warning(self, "Добавление", "Не удалось определить длительность файла.")
            return
        try:
            self._checkpoint()
            self.timeline.add(TimelineItem(path=lib.path, kind=kind, start=0.0, end=duration,
                                           has_audio=lib.has_audio, name=lib.name, source_duration=duration))
        except TimelineError as exc:
            QMessageBox.warning(self, "Добавление", str(exc))
            return
        self._mark_dirty()
        self._refresh_items(select=len(self.timeline.items) - 1)

    # Список фрагментов

    def _refresh_items(self, select: int | None = None) -> None:
        current = self.items.currentRow() if select is None else select
        self.items.blockSignals(True)
        self.items.clear()
        for index, item in enumerate(self.timeline.items):
            label = (f"{index + 1}. {item.name or Path(item.path).name}\n"
                     f"{format_duration(item.start)} – {format_duration(item.end)}  ({item.length:.1f} с)")
            self.items.addItem(QListWidgetItem(label))
        self.items.blockSignals(False)
        if self.timeline.items:
            self.items.setCurrentRow(min(max(current, 0), len(self.timeline.items) - 1))
        self.total_label.setText(f"Фрагментов: {len(self.timeline.items)}  ·  Длительность: {format_duration(self.timeline.duration)}")
        self.slider.setRange(0, int(self.timeline.duration * 1000))
        self._update_buttons()
        self._update_time_label(self._global_position())
        self.export_btn.setEnabled(bool(self.timeline.items) and self._export_worker is None)
        self._update_history_buttons()

    def _selected(self) -> int | None:
        row = self.items.currentRow()
        return row if 0 <= row < len(self.timeline.items) else None

    def _on_framing_changed(self, _index: int) -> None:
        index = self._selected()
        if index is None or self._refreshing:
            return
        value = self.framing.currentData()
        if value is not None and self.timeline.items[index].framing != value:
            self._checkpoint()
            self.timeline.items[index].framing = value
            self._mark_dirty()

    def _update_buttons(self) -> None:
        index = self._selected()
        has = index is not None
        self._refreshing = True
        try:
            if has:
                self.framing.setCurrentIndex(max(0, self.framing.findData(self.timeline.items[index].framing)))
        finally:
            self._refreshing = False
        self.framing.setEnabled(has and self.timeline.items[index].kind == "video")
        for btn in (self.set_start_btn, self.set_end_btn, self.delete_item_btn, self.cut_silence_btn):
            btn.setEnabled(has)
        self.fragment_more.setEnabled(has)
        self.up_btn.setEnabled(has and index > 0)
        self.down_btn.setEnabled(has and index < len(self.timeline.items) - 1)
        self.split_btn.setEnabled(bool(self.timeline.items))
        self.play_btn.setEnabled(bool(self.timeline.items))

    def _playhead_offset_in(self, index: int) -> float | None:
        """Смещение курсора внутри фрагмента index (в секундах исходника) или None, если курсор в другом месте."""
        located = self.timeline.locate(self._global_position())
        if located is None or located[0] != index:
            return None
        item = self.timeline.items[index]
        return item.start + located[1]

    def set_start_at_playhead(self) -> None:
        index = self._selected()
        if index is None:
            return
        source_time = self._playhead_offset_in(index)
        if source_time is None:
            QMessageBox.information(self, "Обрезка", "Поставьте курсор внутри выбранного фрагмента.")
            return
        try:
            self._checkpoint()
            self.timeline.set_start(index, source_time)
        except TimelineError as exc:
            QMessageBox.warning(self, "Обрезка", str(exc))
            return
        self._mark_dirty()
        self._refresh_items(select=index)

    def set_end_at_playhead(self) -> None:
        index = self._selected()
        if index is None:
            return
        source_time = self._playhead_offset_in(index)
        if source_time is None:
            QMessageBox.information(self, "Обрезка", "Поставьте курсор внутри выбранного фрагмента.")
            return
        try:
            self._checkpoint()
            self.timeline.set_end(index, source_time)
        except TimelineError as exc:
            QMessageBox.warning(self, "Обрезка", str(exc))
            return
        self._mark_dirty()
        self._refresh_items(select=index)

    def split_at_playhead(self) -> None:
        try:
            self._checkpoint()
            self.timeline.split_at(self._global_position())
        except TimelineError as exc:
            QMessageBox.information(self, "Разрез", str(exc))
            return
        self._mark_dirty()
        self._refresh_items()

    def delete_selected(self) -> None:
        index = self._selected()
        if index is None:
            return
        self._player.stop()
        self._checkpoint()
        self.timeline.delete(index)
        self._mark_dirty()
        self._refresh_items(select=min(index, len(self.timeline.items) - 1))

    def remove_pauses(self) -> None:
        """Заменяет выбранный фрагмент речевыми частями. Паузы короче 0.6 с остаются внутри фразы."""
        index = self._selected()
        if index is None or self._silence_worker is not None:
            return
        item = self.timeline.items[index]
        if item.kind != "video":
            QMessageBox.information(self, "Паузы", "Паузы удаляются только из видео.")
            return
        ffmpeg = self.ctx.ffmpeg
        if not ffmpeg:
            QMessageBox.warning(self, "Паузы", "Не найден ffmpeg.")
            return
        cache_root = cache_dir() / "analysis"

        def job(report, cancel):
            report(0.1, "Поиск пауз")
            return cut_items_for_item(item, ffmpeg, cache_root, cancel=cancel)

        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.succeeded.connect(lambda result: self._on_pauses_cut(index, result))
        worker.failed.connect(lambda msg: (QMessageBox.warning(self, "Паузы", msg), self._refresh_items(select=index)))
        worker.finished.connect(lambda: setattr(self, "_silence_worker", None))
        self._silence_worker = worker
        self.total_label.setText("Ищем паузы…")
        worker.start()

    def _on_pauses_cut(self, index: int, result: object) -> None:
        items, source = result  # type: ignore[misc]
        if not items:
            QMessageBox.information(self, "Паузы", "Речь в этом фрагменте не найдена.")
            self._refresh_items(select=index)
            return
        self._checkpoint()
        self.timeline.replace(index, items)
        self._mark_dirty()
        self.export_status.setText(
            f"Паузы убраны: {len(items)} речевых частей (источник: {'транскрипт' if source == 'transcript' else 'поиск тишины'})."
        )
        self._refresh_items(select=index)

    def move_selected(self, step: int) -> None:
        index = self._selected()
        if index is None:
            return
        self._checkpoint()
        self.timeline.move(index, step)
        self._mark_dirty()
        self._refresh_items(select=index + step)

    # Предпросмотр

    def _global_position(self) -> float:
        """Курсор на общей шкале монтажа, секунды."""
        return self._playhead_time

    def _update_time_label(self, t: float) -> None:
        self.playhead_label.setText(f"{format_duration(t)} / {format_duration(self.timeline.duration)}")

    def _seek_global(self, t: float, play: bool = False) -> None:
        if not self.timeline.items:
            return
        self._playhead_time = max(0.0, min(t, self.timeline.duration))
        located = self.timeline.locate(self._playhead_time)
        if located is None:
            return
        index, offset = located
        item = self.timeline.items[index]
        self._play_index = index
        target_ms = int((item.start + offset) * 1000)
        if self._player.source().toLocalFile() != item.path:
            self._pending_seek_ms = target_ms
            self._player.setSource(QUrl.fromLocalFile(item.path))
        else:
            self._player.setPosition(target_ms)
        if play:
            self._playing = True
            self._player.play()
        self._update_time_label(self._playhead_time)
        self.slider.blockSignals(True)
        self.slider.setValue(int(self._playhead_time * 1000))
        self.slider.blockSignals(False)

    def _seek_from_slider(self) -> None:
        self._seek_global(self.slider.value() / 1000, play=self._playing)

    def _seek_to_item_start(self) -> None:
        index = self._selected()
        if index is None:
            return
        self._seek_global(self.timeline.starts()[index])

    def toggle_play(self) -> None:
        if not self.timeline.items:
            return
        if self._playing:
            self._playing = False
            self._player.pause()
            return
        self._seek_global(self._playhead_time if self._playhead_time < self.timeline.duration else 0.0, play=True)

    def _on_playback_state(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setText("❚❚ Пауза" if playing else "▶ Воспроизвести")

    def _on_media_status(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self._pending_seek_ms is not None:
            self._player.setPosition(self._pending_seek_ms)
            self._pending_seek_ms = None
            if self._playing:
                self._player.play()

    def _on_position(self, position_ms: int) -> None:
        if not self._playing or not self.timeline.items:
            return
        index = self._play_index
        if not 0 <= index < len(self.timeline.items):
            return
        item = self.timeline.items[index]
        pos = position_ms / 1000
        if pos >= item.end - 0.02:
            next_index = index + 1
            if next_index >= len(self.timeline.items):
                self._playing = False
                self._player.pause()
                self._playhead_time = self.timeline.duration
                self._update_time_label(self._playhead_time)
                return
            self._seek_global(self.timeline.starts()[next_index], play=True)
            return
        offset = max(0.0, pos - item.start)
        self._playhead_time = self.timeline.starts()[index] + offset
        self._update_time_label(self._playhead_time)
        self.slider.blockSignals(True)
        self.slider.setValue(int(self._playhead_time * 1000))
        self.slider.blockSignals(False)

    # Экспорт

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Папка для экспорта", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)

    def _output_path(self) -> Path:
        name = "".join(c for c in (self.name_edit.text().strip() or "montage") if c not in '\\/:*?"<>|') or "montage"
        folder = Path(self.folder_edit.text().strip() or ".")
        candidate = folder / f"{name}.mp4"
        n = 2
        while candidate.exists():
            candidate = folder / f"{name} ({n}).mp4"
            n += 1
        return candidate

    def start_export(self) -> None:
        if self._export_worker is not None or not self.timeline.items:
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Экспорт", "Не найден ffmpeg или ffprobe.")
            return
        settings = ExportSettings(
            aspect=self.aspect.currentData(),
            short_side=int(self.short_side.currentData()),
            fps=int(self.fps.currentData()),
            codec=self.codec.currentData(),
        )
        encoder = self.ctx.encoder_for(settings.codec)
        if encoder is None:
            QMessageBox.warning(self, "Экспорт", "Нет работающего энкодера для выбранного кодека.")
            return
        folder = Path(self.folder_edit.text().strip() or ".")
        if not folder.is_dir():
            QMessageBox.warning(self, "Экспорт", f"Папка не существует:\n{folder}")
            return
        output = self._output_path()
        ffmpeg, ffprobe = self.ctx.ffmpeg, self.ctx.ffprobe
        try:
            overlay = self.timeline.export_overlay(self.ad.template())
        except (AdTemplateError, TimelineError) as exc:
            QMessageBox.warning(self, "Экспорт", str(exc))
            return
        text_dir = self.ctx.thumbs_dir / "ad_text"
        finisher = make_finisher(overlay, ffmpeg, ffprobe or "ffprobe", encoder, text_dir)

        style = self.subtitle_panel.style()
        threads = self.ctx.governor.threads()
        duration = self.timeline.duration
        cache_root = cache_dir() / "analysis"
        timeline_snapshot = Timeline.from_json(self.timeline.to_json())

        def job(report, cancel):
            crop_paths = _face_crop_paths(timeline_snapshot, settings.aspect, report, cancel)
            segments = timeline_snapshot.to_segments(crop_paths)
            if not style.enabled:
                return export(segments, settings, encoder, output, ffmpeg,
                              on_progress=lambda fraction: report(fraction, "Экспорт"), cancel=cancel,
                              threads=threads, overlay=overlay, text_dir=text_dir)
            # Сначала монтаж без субтитров, затем речь вшивается на его шкале времени.
            plain = output.with_name(f"{output.stem}.plain.mp4")
            try:
                export(segments, settings, encoder, plain, ffmpeg,
                       on_progress=lambda fraction: report(fraction * 0.5, "Монтаж"), cancel=cancel,
                       threads=threads)
                words, _missing = timeline_words(timeline_snapshot, cache_root, ensure=True,
                                                 report=report, cancel=cancel)
                return render_subtitled(plain, duration, words, output, aspect=settings.aspect,
                                        subtitles=style,
                                        on_progress=lambda fraction: report(0.5 + fraction * 0.5, "Субтитры"),
                                        cancel=cancel, finish=finisher)
            finally:
                plain.unlink(missing_ok=True)

        worker = TaskWorker(limited(self.ctx.governor, job), self)
        worker.progress.connect(lambda fraction, _t: self.export_progress.setValue(int(fraction * 100)))
        worker.succeeded.connect(lambda path: self._on_export_done(Path(str(path)), ffprobe))
        worker.failed.connect(lambda msg: self.export_status.setText(f"Экспорт не удался: {msg}"))
        worker.cancelled.connect(lambda: self.export_status.setText("Экспорт отменён"))
        worker.finished.connect(self._on_export_finished)
        self._export_worker = worker
        self.export_progress.setValue(0)
        self.export_progress.setVisible(True)
        self.cancel_btn.setVisible(True)
        self.export_btn.setEnabled(False)
        self.export_status.setText(f"Экспорт: {output.name}")
        worker.start()

    def _on_export_done(self, path: Path, ffprobe: str) -> None:
        self.export_status.setText(f"Готово: {path}")
        try:
            info = probe(path, ffprobe)
            self.ctx.db.add_library_item(info, "clip", None, path.stat().st_size)
        except (MediaError, OSError):
            self.export_status.setText(f"Готово: {path}. В библиотеку не добавлен (не удалось прочитать файл)")

    def _cancel_export(self) -> None:
        if self._export_worker is not None:
            self._export_worker.request_cancel()

    def _on_export_finished(self) -> None:
        self._export_worker = None
        self.export_progress.setVisible(False)
        self.cancel_btn.setVisible(False)
        self._update_buttons()
        self.export_btn.setEnabled(bool(self.timeline.items))

    def shutdown(self) -> None:
        self._player.stop()
        if self._export_worker is not None:
            self._export_worker.request_cancel()
            self._export_worker.wait(15000)
