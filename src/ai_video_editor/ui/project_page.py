"""Страница «Создание видео»: материалы, предпросмотр, таймлайн и экспорт.

Каждое изменение сразу пишется в базу, поэтому проект сохраняется автоматически.
"""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QSize, QUrl, Qt, Signal
from PySide6.QtGui import QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QInputDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.ui.more_button import more_button
from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import (
    CODECS,
    FPS_OPTIONS,
    SHORT_SIDES,
    ExportSettings,
    Segment,
    estimate_size_bytes,
    export,
    frame_size,
)
from ai_video_editor.app_platform.paths import cache_dir
from ai_video_editor.core.formatting import format_duration, format_size
from ai_video_editor.core.importer import analyze_files, collect_media_files
from ai_video_editor.core.resources import limited
from ai_video_editor.storage.db import ClipRow, MediaRow
from ai_video_editor.core.ad_templates import AdTemplateError, AdTemplateStore
from ai_video_editor.ui.ad_choice import AdChoice
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

MEDIA_FILTER = (
    "Медиафайлы (*.mp4 *.mov *.mkv *.avi *.webm *.mp3 *.wav *.png *.jpg *.jpeg);;Все файлы (*)"
)
CODEC_LABELS = {"h264": "H.264", "h265": "H.265"}
RESOLUTION_LABELS = {720: "720p", 1080: "1080p", 1440: "1440p", 2160: "4K"}
_UNSAFE_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class ProjectPage(QWidget):
    back_requested = Signal()
    media_changed = Signal()  # список материалов изменился (импорт, ссылка, удаление)

    def __init__(self, ctx: AppContext, compact: bool = False) -> None:
        """compact=True: только материалы проекта (для AI Монтажа). Таймлайн и экспорт скрыты."""
        super().__init__()
        self.ctx = ctx
        self.compact = compact
        self.project_id: int | None = None
        self._media: dict[int, MediaRow] = {}
        self._import_worker: TaskWorker | None = None
        self._download_worker: TaskWorker | None = None
        self._export_worker: TaskWorker | None = None
        self._pending_seek_ms: int | None = None
        self._play_end_ms: int | None = None

        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.positionChanged.connect(self._on_position)
        self._player.errorOccurred.connect(lambda _e, msg: self._set_status(f"Ошибка воспроизведения: {msg}"))

        self._build_ui()
        self.setAcceptDrops(True)
        self._show_empty()

    # Построение интерфейса

    def _build_ui(self) -> None:
        self.stack = QStackedWidget()

        self.empty_label = QLabel("Выберите проект.")
        self.empty_label.setObjectName("hint")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.title_label = QLabel()
        self.title_label.setObjectName("title")
        back = QPushButton("← Проекты")
        back.clicked.connect(self.back_requested.emit)
        self.status_label = QLabel()
        self.status_label.setObjectName("status")
        top = QHBoxLayout()
        top.addWidget(back)
        top.addWidget(self.title_label)
        top.addStretch(1)
        top.addWidget(self.status_label)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_media_panel())
        splitter.addWidget(self._build_preview_panel())
        splitter.addWidget(self._build_timeline_panel())
        splitter.setSizes([420, 420, 440])
        if self.compact:
            back.setVisible(False)
            self.title_label.setVisible(False)
            splitter.widget(1).setVisible(False)
            splitter.widget(2).setVisible(False)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.addLayout(top)
        content_layout.addWidget(splitter, 1)

        self.stack.addWidget(self.empty_label)
        self.stack.addWidget(content)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.addWidget(self.stack)

        # Delete удаляет выбранный элемент в той панели, где стоит фокус.
        shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self._on_delete_key)

    def _build_media_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)

        label = QLabel("Материалы")
        label.setObjectName("section")
        # Один вход для всех способов добавления; у каждого пункта своя доступность.
        self.add_menu = more_button([
            ("Файлы…", self._pick_files),
            ("Папку…", self._pick_folder),
            ("По ссылке…", self._pick_url),
        ], text="Добавить ▾")
        self.add_files_btn = self.add_menu.action_map["Файлы…"]
        self.add_folder_btn = self.add_menu.action_map["Папку…"]
        self.url_btn = self.add_menu.action_map["По ссылке…"]
        self.remove_media_btn = QPushButton("Удалить выбранные")
        self.remove_media_btn.setObjectName("danger")
        self.remove_media_btn.clicked.connect(self.remove_selected_media)
        buttons = FlowBox()
        buttons.addWidget(self.add_menu)
        buttons.addWidget(self.remove_media_btn)

        self.media_list = QListWidget()
        self.media_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.media_list.setIconSize(QSize(160, 90))
        self.media_list.setGridSize(QSize(190, 150))
        self.media_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.media_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.media_list.setWordWrap(True)
        self.media_list.currentItemChanged.connect(self._on_media_selected)

        hint = QLabel("Перетащите видео, фото, аудио или папки в окно.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.import_progress = QProgressBar()
        self.import_progress.setVisible(False)

        layout.addWidget(label)
        layout.addWidget(buttons)
        layout.addWidget(self.media_list, 1)
        layout.addWidget(hint)
        layout.addWidget(self.import_progress)
        return panel

    def _build_preview_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)

        label = QLabel("Предпросмотр")
        label.setObjectName("section")

        self.video = QVideoWidget()
        self._player.setVideoOutput(self.video)
        self.image_view = QLabel()
        self.image_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_view.setMinimumSize(240, 135)
        self.preview_stack = QStackedWidget()
        self.preview_stack.addWidget(self.video)
        self.preview_stack.addWidget(self.image_view)

        self.preview_info = QLabel("Выберите материал или фрагмент")
        self.preview_info.setObjectName("hint")
        self.play_btn = QPushButton("▶ Воспроизвести")
        self.play_btn.clicked.connect(self._toggle_play)

        layout.addWidget(label)
        layout.addWidget(self.preview_stack, 1)
        layout.addWidget(self.preview_info)
        layout.addWidget(self.play_btn)
        return panel

    def _build_timeline_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)

        label = QLabel("Таймлайн")
        label.setObjectName("section")
        self.clip_list = QListWidget()
        self.clip_list.currentItemChanged.connect(self._on_clip_selected)

        self.add_clip_btn = QPushButton("Добавить в ролик")
        self.add_clip_btn.setObjectName("primary")
        self.add_clip_btn.clicked.connect(self.add_selected_media_to_timeline)
        # Порядок и удаление выбранного фрагмента — в одном меню.
        self.clip_more = more_button([
            ("Выше", lambda: self._move_selected_clip(-1)),
            ("Ниже", lambda: self._move_selected_clip(1)),
            None,
            ("Убрать из ролика", self.remove_selected_clip),
        ])
        self.up_btn = self.clip_more.action_map["Выше"]
        self.down_btn = self.clip_more.action_map["Ниже"]
        self.remove_clip_btn = self.clip_more.action_map["Убрать из ролика"]
        clip_buttons = FlowBox()
        clip_buttons.addWidget(self.add_clip_btn)
        clip_buttons.addWidget(self.clip_more)

        trim_box = QGroupBox("Обрезка выбранного фрагмента")
        trim_form = QFormLayout(trim_box)
        self.in_spin = QDoubleSpinBox()
        self.out_spin = QDoubleSpinBox()
        for spin in (self.in_spin, self.out_spin):
            spin.setDecimals(2)
            spin.setSingleStep(0.1)
            spin.setSuffix(" с")
        self.apply_trim_btn = QPushButton("Применить обрезку")
        self.apply_trim_btn.clicked.connect(self.apply_trim)
        trim_form.addRow("Начало:", self.in_spin)
        trim_form.addRow("Конец:", self.out_spin)
        trim_form.addRow(self.apply_trim_btn)

        export_box = QGroupBox("Экспорт")
        export_form = QFormLayout(export_box)
        self.aspect_combo = QComboBox()
        for aspect, hint in (("9:16", "TikTok, Shorts, Reels"), ("16:9", "YouTube"), ("1:1", "квадрат"), ("4:5", "вертикаль")):
            self.aspect_combo.addItem(f"{aspect} — {hint}", aspect)
        self.resolution_combo = QComboBox()
        for side in SHORT_SIDES:
            self.resolution_combo.addItem(RESOLUTION_LABELS[side], side)
        self.fps_combo = QComboBox()
        for fps in FPS_OPTIONS:
            self.fps_combo.addItem(f"{fps} кадр/с", fps)
        self.codec_combo = QComboBox()
        for codec in CODECS:
            self.codec_combo.addItem(CODEC_LABELS[codec], codec)
        for combo in (self.aspect_combo, self.resolution_combo, self.fps_combo, self.codec_combo):
            combo.currentIndexChanged.connect(self._on_export_settings_changed)

        self.folder_edit = QLineEdit()
        self.folder_edit.editingFinished.connect(self._on_folder_edited)
        self.folder_btn = QPushButton("Обзор…")
        self.folder_btn.clicked.connect(self._pick_output_folder)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(self.folder_btn)

        self.encoder_label = QLabel()
        self.encoder_label.setWordWrap(True)
        self.estimate_label = QLabel()
        self.estimate_label.setWordWrap(True)
        self.estimate_label.setObjectName("hint")

        export_form.addRow("Формат:", self.aspect_combo)
        export_form.addRow("Качество:", self.resolution_combo)
        export_form.addRow("Кадры:", self.fps_combo)
        export_form.addRow("Кодек:", self.codec_combo)
        self.ad = AdChoice(AdTemplateStore(self.ctx.db))
        export_form.addRow("Папка:", folder_row)
        export_form.addRow(self.ad)
        export_form.addRow("Кодирование:", self.encoder_label)
        export_form.addRow(self.estimate_label)

        self.export_btn = QPushButton("Экспортировать ролик")
        self.export_btn.setObjectName("primary")
        self.export_btn.clicked.connect(self.start_export)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.clicked.connect(self._cancel_running)
        self.cancel_btn.setVisible(False)
        self.export_progress = QProgressBar()
        self.export_progress.setVisible(False)
        export_buttons = FlowBox()
        export_buttons.addWidget(self.export_btn, 1)
        export_buttons.addWidget(self.cancel_btn)

        layout.addWidget(label)
        layout.addWidget(self.clip_list, 1)
        layout.addWidget(clip_buttons)
        layout.addWidget(trim_box)
        layout.addWidget(export_box)
        layout.addWidget(self.export_progress)
        layout.addWidget(export_buttons)
        return panel

    # Состояние страницы

    def reload_timeline(self) -> None:
        """Перечитывает таймлайн после изменений на другой странице (например, AI-монтажа)."""
        if self.project_id is not None:
            self._load_clips()
            self._update_export_state()

    def _show_empty(self) -> None:
        self.project_id = None
        self.title_label.setText("")
        self.stack.setCurrentWidget(self.empty_label)

    def set_project(self, project_id: int) -> None:
        project = self.ctx.db.get_project(project_id)
        if project is None:
            self._show_empty()
            return
        self.project_id = project_id
        self.title_label.setText(project.name)
        self.stack.setCurrentIndex(1)

        self._load_media()
        self._load_clips()

        widgets = (self.aspect_combo, self.resolution_combo, self.fps_combo, self.codec_combo)
        for widget in widgets:
            widget.blockSignals(True)
        self.aspect_combo.setCurrentIndex(self.aspect_combo.findData(project.export_settings.aspect))
        self.resolution_combo.setCurrentIndex(self.resolution_combo.findData(project.export_settings.short_side))
        self.fps_combo.setCurrentIndex(self.fps_combo.findData(project.export_settings.fps))
        self.codec_combo.setCurrentIndex(self.codec_combo.findData(project.export_settings.codec))
        for widget in widgets:
            widget.blockSignals(False)
        self.folder_edit.setText(project.folder)
        self._set_status("")
        self._update_export_state()

    def _current_export_settings(self) -> ExportSettings:
        return ExportSettings(
            aspect=self.aspect_combo.currentData(),
            short_side=self.resolution_combo.currentData(),
            fps=self.fps_combo.currentData(),
            codec=self.codec_combo.currentData(),
        )

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def refresh_encoders(self) -> None:
        self._update_export_state()

    def _update_export_state(self) -> None:
        settings = self._current_export_settings()
        encoder = self.ctx.encoder_for(settings.codec)
        if self.ctx.encoder_checks is None:
            self.encoder_label.setText("проверяется…")
        elif encoder is None:
            self.encoder_label.setText("нет рабочего энкодера для этого кодека")
        else:
            self.encoder_label.setText(f"{encoder.label} ({encoder.name})")
        self._update_estimate()

        busy = self._export_worker is not None
        has_clips = bool(self.ctx.db.list_clips(self.project_id)) if self.project_id else False
        self.export_btn.setEnabled(
            self.project_id is not None and has_clips and encoder is not None and not busy and self.ctx.tools_ready
        )
        has_project = self.project_id is not None
        self.add_menu.setEnabled(has_project)
        self.add_files_btn.setEnabled(has_project and self._import_worker is None)
        self.add_folder_btn.setEnabled(has_project and self._import_worker is None)
        self.url_btn.setEnabled(has_project and self._download_worker is None)

    def _update_estimate(self) -> None:
        if self.project_id is None:
            self.estimate_label.setText("")
            return
        clips = self.ctx.db.list_clips(self.project_id)
        total = sum(c.out_point - c.in_point for c in clips)
        settings = self._current_export_settings()
        width, height = frame_size(settings.aspect, settings.short_side)
        if not clips:
            self.estimate_label.setText("Добавьте фрагменты в ролик, чтобы увидеть параметры экспорта.")
            return
        self.estimate_label.setText(
            f"Длительность {format_duration(total)} · {width}×{height} · {settings.fps} FPS · "
            f"{CODEC_LABELS[settings.codec]} · примерно {format_size(estimate_size_bytes(total, settings))}"
        )

    # Материалы

    def _load_media(self) -> None:
        self.media_list.clear()
        self._media = {}
        if self.project_id is None:
            return
        for row in self.ctx.db.list_media(self.project_id):
            self._media[row.id] = row
            info = row.info
            if info.kind == "audio":
                details = f"аудио · {format_duration(info.duration)}"
            else:
                details = f"{format_duration(info.duration)} · {info.width}×{info.height}"
            item = QListWidgetItem(f"{info.name}\n{details}")
            item.setData(Qt.ItemDataRole.UserRole, row.id)
            if row.thumb_path and Path(row.thumb_path).is_file():
                item.setIcon(QIcon(QPixmap(row.thumb_path)))
            self.media_list.addItem(item)

    def _pick_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Выберите файлы", "", MEDIA_FILTER)
        if paths:
            self.import_paths(paths)

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Выберите папку с материалами")
        if folder:
            self.import_paths([folder])

    def _pick_url(self) -> None:
        url, ok = QInputDialog.getText(
            self,
            "Скачать видео по ссылке",
            "Ссылка (YouTube, Twitch, TikTok, прямая ссылка на mp4):",
        )
        url = url.strip()
        if ok and url:
            self._start_download(url)

    def _start_download(self, url: str) -> None:
        if self.project_id is None or self._download_worker is not None:
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Нет ffmpeg", "Не найдены ffmpeg и ffprobe. Скачивание невозможно.")
            return
        from ai_video_editor.engine import downloader  # импорт здесь: движку нужна настроенная среда

        dest = cache_dir() / "downloads"
        worker = TaskWorker(
            lambda report, _cancel: downloader.download(url, dest, progress=report),
            self,
        )
        worker.progress.connect(self._on_import_progress)
        worker.succeeded.connect(self._on_downloaded)
        worker.failed.connect(lambda msg: QMessageBox.critical(self, "Ошибка загрузки", msg))
        worker.finished.connect(self._on_download_finished)
        self._download_worker = worker
        self.import_progress.setVisible(True)
        self.import_progress.setValue(0)
        self._set_status("Скачивание…")
        self._update_export_state()
        worker.start()

    def _on_downloaded(self, meta: object) -> None:
        info = meta if isinstance(meta, dict) else {}
        if info.get("fallback") and info.get("fallback_reason"):
            # Откат качества показываем явно, а не молча.
            QMessageBox.information(
                self,
                "Качество понижено",
                f"Запрошенное качество недоступно, скачано в более низком.\nПричина: {info['fallback_reason']}",
            )
        path = info.get("path")
        if path:
            self.import_paths([str(path)])

    def _on_download_finished(self) -> None:
        self._download_worker = None
        self._update_export_state()

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - имя из Qt
        if self.project_id is not None and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.import_paths(paths)
            event.acceptProposedAction()

    def import_paths(self, paths: list[str]) -> None:
        if self.project_id is None:
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Нет ffmpeg", "Не найдены ffmpeg и ffprobe. Импорт невозможен.")
            return
        if self._import_worker is not None:
            self._set_status("Импорт уже выполняется, дождитесь окончания")
            return

        files, skipped = collect_media_files(paths)
        if not files:
            self._report_problems([], skipped)
            return

        ffprobe, ffmpeg, thumbs = self.ctx.ffprobe, self.ctx.ffmpeg, self.ctx.thumbs_dir
        project_id = self.project_id
        worker = TaskWorker(
            lambda report, cancel: analyze_files(files, ffprobe, ffmpeg, thumbs, report, cancel), self
        )
        worker.progress.connect(self._on_import_progress)
        worker.succeeded.connect(lambda result: self._on_imported(project_id, result, skipped))
        worker.failed.connect(lambda msg: self._report_problems([msg], skipped))
        worker.finished.connect(self._on_import_finished)
        self._import_worker = worker

        self.import_progress.setVisible(True)
        self.import_progress.setValue(0)
        self._update_export_state()
        worker.start()

    def _on_import_progress(self, fraction: float, text: str) -> None:
        self.import_progress.setValue(int(fraction * 100))
        self._set_status(text)

    def _on_imported(self, project_id: int, result: object, skipped: list[str]) -> None:
        analyzed, errors = result  # type: ignore[misc]
        added = 0
        for item in analyzed:
            if self.ctx.db.add_media(project_id, item.info, item.thumb_path) is not None:
                added += 1
        if project_id == self.project_id:
            self._load_media()
        self._set_status(f"Добавлено материалов: {added}")
        self._report_problems(errors, skipped)
        self.media_changed.emit()

    def _on_import_finished(self) -> None:
        self._import_worker = None
        self.import_progress.setVisible(False)
        self._update_export_state()

    def _report_problems(self, errors: list[str], skipped: list[str]) -> None:
        problems = [*errors, *skipped]
        if not problems:
            return
        shown = "\n".join(problems[:10])
        more = f"\n… и ещё {len(problems) - 10}" if len(problems) > 10 else ""
        QMessageBox.warning(self, "Часть файлов не добавлена", shown + more)

    def remove_selected_media(self) -> None:
        if self.project_id is None:
            return
        items = self.media_list.selectedItems()
        if not items:
            return
        ids = [int(item.data(Qt.ItemDataRole.UserRole)) for item in items]
        used = [c for c in self.ctx.db.list_clips(self.project_id) if c.media_id in ids]
        if used:
            answer = QMessageBox.question(
                self,
                "Удалить материалы",
                f"{len(used)} фрагмент(ов) в ролике используют эти файлы и тоже будут удалены. Продолжить?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        for media_id in ids:
            self.ctx.db.remove_media(media_id)
        self._load_media()
        self._load_clips()
        self._update_export_state()
        self.media_changed.emit()

    def _on_media_selected(self, current: QListWidgetItem | None, _previous) -> None:
        if current is None:
            return
        media = self._media.get(int(current.data(Qt.ItemDataRole.UserRole)))
        if media is not None:
            self._show_media(media, start=0.0, end=None)

    def _on_delete_key(self) -> None:
        if self.clip_list.hasFocus():
            self.remove_selected_clip()
        elif self.media_list.hasFocus():
            self.remove_selected_media()

    # Таймлайн

    def _load_clips(self) -> None:
        self.clip_list.clear()
        if self.project_id is None:
            return
        for index, clip in enumerate(self.ctx.db.list_clips(self.project_id), start=1):
            media = self._media.get(clip.media_id)
            if media is None:
                continue
            text = (
                f"{index}. {media.info.name}\n"
                f"{format_duration(clip.in_point)} → {format_duration(clip.out_point)}  "
                f"({format_duration(clip.out_point - clip.in_point)})"
            )
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, clip.id)
            self.clip_list.addItem(item)
        self._update_trim_controls(None)

    def _clip_by_id(self, clip_id: int) -> ClipRow | None:
        if self.project_id is None:
            return None
        return next((c for c in self.ctx.db.list_clips(self.project_id) if c.id == clip_id), None)

    def add_selected_media_to_timeline(self) -> None:
        if self.project_id is None:
            return
        item = self.media_list.currentItem()
        if item is None:
            self._set_status("Сначала выберите материал")
            return
        media = self._media.get(int(item.data(Qt.ItemDataRole.UserRole)))
        if media is None:
            return
        if media.info.kind == "audio":
            QMessageBox.information(
                self,
                "Аудио",
                "Аудиофайлы пока не добавляются в ролик. Звуковая дорожка появится на этапе 3.",
            )
            return
        self.ctx.db.add_clip(self.project_id, media.id, 0.0, media.info.duration)
        self._load_clips()
        self.clip_list.setCurrentRow(self.clip_list.count() - 1)
        self._update_export_state()

    def _on_clip_selected(self, current: QListWidgetItem | None, _previous) -> None:
        if current is None:
            self._update_trim_controls(None)
            return
        clip = self._clip_by_id(int(current.data(Qt.ItemDataRole.UserRole)))
        if clip is None:
            return
        media = self._media.get(clip.media_id)
        self._update_trim_controls(clip)
        if media is not None:
            self._show_media(media, start=clip.in_point, end=clip.out_point)

    def _update_trim_controls(self, clip: ClipRow | None) -> None:
        enabled = clip is not None
        for widget in (self.in_spin, self.out_spin, self.apply_trim_btn, self.up_btn, self.down_btn, self.remove_clip_btn):
            widget.setEnabled(enabled)
        if clip is None:
            return
        media = self._media.get(clip.media_id)
        duration = media.info.duration if media else clip.out_point
        for spin in (self.in_spin, self.out_spin):
            spin.blockSignals(True)
            spin.setRange(0.0, duration)
        self.in_spin.setValue(clip.in_point)
        self.out_spin.setValue(clip.out_point)
        for spin in (self.in_spin, self.out_spin):
            spin.blockSignals(False)

    def apply_trim(self) -> None:
        item = self.clip_list.currentItem()
        if item is None:
            return
        clip_id = int(item.data(Qt.ItemDataRole.UserRole))
        start, end = self.in_spin.value(), self.out_spin.value()
        if end - start < 0.1:
            QMessageBox.warning(self, "Обрезка", "Конец фрагмента должен быть больше начала минимум на 0.1 с.")
            return
        self.ctx.db.update_clip_range(clip_id, start, end)
        self._reload_clips_keeping(clip_id)

    def remove_selected_clip(self) -> None:
        item = self.clip_list.currentItem()
        if item is None:
            return
        self.ctx.db.remove_clip(int(item.data(Qt.ItemDataRole.UserRole)))
        self._load_clips()
        self._update_export_state()

    def _move_selected_clip(self, step: int) -> None:
        item = self.clip_list.currentItem()
        if item is None or self.project_id is None:
            return
        clip_id = int(item.data(Qt.ItemDataRole.UserRole))
        self.ctx.db.move_clip(self.project_id, clip_id, step)
        self._reload_clips_keeping(clip_id)

    def _reload_clips_keeping(self, clip_id: int) -> None:
        self._load_clips()
        for i in range(self.clip_list.count()):
            if int(self.clip_list.item(i).data(Qt.ItemDataRole.UserRole)) == clip_id:
                self.clip_list.setCurrentRow(i)
                break
        self._update_export_state()

    # Предпросмотр

    def _show_media(self, media: MediaRow, start: float, end: float | None) -> None:
        info = media.info
        self.preview_info.setText(f"{info.name} · {info.width}×{info.height} · {format_duration(info.duration)}")
        self._player.pause()
        self._play_end_ms = None if end is None else int(end * 1000)
        if info.kind == "image":
            self._pending_seek_ms = None
            self.preview_stack.setCurrentWidget(self.image_view)
            source = media.thumb_path or info.path
            pixmap = QPixmap(source)
            self.image_view.setPixmap(pixmap.scaled(self.image_view.size(), Qt.AspectRatioMode.KeepAspectRatio))
            self.play_btn.setEnabled(False)
            return
        if info.kind == "audio":
            self.preview_stack.setCurrentWidget(self.image_view)
            self.image_view.setText("Аудиофайл")
            self.play_btn.setEnabled(True)
        else:
            self.preview_stack.setCurrentWidget(self.video)
            self.play_btn.setEnabled(True)
        self._player.setSource(QUrl.fromLocalFile(info.path))
        self._pending_seek_ms = int(start * 1000)
        self.play_btn.setText("▶ Воспроизвести")

    def _toggle_play(self) -> None:
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            self.play_btn.setText("▶ Воспроизвести")
            return
        if self._pending_seek_ms is not None and self._player.mediaStatus() in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            self._player.setPosition(self._pending_seek_ms)
            self._pending_seek_ms = None
        self._player.play()
        self.play_btn.setText("❚❚ Пауза")

    def _on_media_status(self, status) -> None:
        if self._pending_seek_ms is not None and status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            self._player.setPosition(self._pending_seek_ms)
            self._pending_seek_ms = None

    def _on_position(self, position_ms: int) -> None:
        # Если выбран фрагмент, воспроизведение останавливается на его конце.
        if self._play_end_ms is not None and position_ms >= self._play_end_ms:
            self._player.pause()
            self._player.setPosition(self._play_end_ms)
            self.play_btn.setText("▶ Воспроизвести")

    # Экспорт

    def _on_export_settings_changed(self) -> None:
        if self.project_id is None:
            return
        self.ctx.db.set_export_settings(self.project_id, self._current_export_settings())
        self._update_export_state()

    def _on_folder_edited(self) -> None:
        if self.project_id is None:
            return
        folder = self.folder_edit.text().strip()
        if folder:
            self.ctx.db.set_project_folder(self.project_id, folder)

    def _pick_output_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Папка для готового ролика", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)
            self._on_folder_edited()

    def _segments(self) -> list[Segment]:
        segments: list[Segment] = []
        for clip in self.ctx.db.list_clips(self.project_id):
            media = self._media.get(clip.media_id)
            if media is None:
                continue
            kind = "image" if media.info.kind == "image" else "video"
            segments.append(
                Segment(
                    path=media.info.path,
                    kind=kind,
                    start=clip.in_point,
                    end=clip.out_point,
                    has_audio=media.info.has_audio,
                )
            )
        return segments

    def _output_path(self, settings: ExportSettings) -> Path:
        project = self.ctx.db.get_project(self.project_id)
        folder = Path(self.folder_edit.text().strip() or project.folder)
        base = _UNSAFE_FILENAME.sub("_", project.name).strip() or "ролик"
        aspect = settings.aspect.replace(":", "x")
        stem = f"{base}_{aspect}_{settings.short_side}p_{settings.fps}fps_{settings.codec}"
        candidate = folder / f"{stem}.mp4"
        counter = 2
        while candidate.exists():
            candidate = folder / f"{stem} ({counter}).mp4"
            counter += 1
        return candidate

    def start_export(self) -> None:
        if self._export_worker is not None or self.project_id is None:
            return
        settings = self._current_export_settings()
        encoder: Encoder | None = self.ctx.encoder_for(settings.codec)
        if encoder is None:
            QMessageBox.warning(self, "Экспорт", "Нет работающего энкодера для выбранного кодека.")
            return
        segments = self._segments()
        if not segments:
            return
        folder = Path(self.folder_edit.text().strip() or ".")
        if not folder.is_dir():
            QMessageBox.warning(self, "Экспорт", f"Папка не существует:\n{folder}\nВыберите другую папку.")
            return
        output = self._output_path(settings)
        ffmpeg = self.ctx.ffmpeg
        try:
            template = self.ad.template()
        except AdTemplateError as exc:
            QMessageBox.warning(self, "Экспорт", str(exc))
            return
        text_dir = self.ctx.thumbs_dir / "ad_text"

        worker = TaskWorker(
            limited(self.ctx.governor, lambda report, cancel: export(
                segments,
                settings,
                encoder,
                output,
                ffmpeg,
                on_progress=lambda fraction: report(fraction, "Экспорт"),
                cancel=cancel,
                threads=self.ctx.governor.threads(),
                overlay=template,
                text_dir=text_dir,
            )),
            self,
        )
        worker.progress.connect(self._on_export_progress)
        worker.succeeded.connect(lambda path: self._on_export_done(Path(str(path))))
        worker.failed.connect(self._on_export_failed)
        worker.cancelled.connect(lambda: self._set_status("Экспорт отменён"))
        worker.finished.connect(self._on_export_finished)
        self._export_worker = worker

        self.export_progress.setValue(0)
        self.export_progress.setVisible(True)
        self.cancel_btn.setVisible(True)
        self._set_status(f"Экспорт: {output.name}")
        self._update_export_state()
        worker.start()

    def _cancel_running(self) -> None:
        if self._export_worker is not None:
            self._export_worker.request_cancel()
            self._set_status("Отмена…")

    def _on_export_progress(self, fraction: float, _text: str) -> None:
        self.export_progress.setValue(int(fraction * 100))

    def _on_export_done(self, path: Path) -> None:
        self._set_status(f"Готово: {path.name}")
        QMessageBox.information(self, "Экспорт завершён", f"Ролик сохранён:\n{path}")

    def _on_export_failed(self, message: str) -> None:
        self._set_status("Ошибка экспорта")
        QMessageBox.critical(self, "Ошибка экспорта", message)

    def _on_export_finished(self) -> None:
        self._export_worker = None
        self.export_progress.setVisible(False)
        self.cancel_btn.setVisible(False)
        self._update_export_state()
