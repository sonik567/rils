"""Библиотека: файлы-источники, готовые ролики и аудио со ссылками на диск, папки, поиск и предпросмотр.

Файлы не копируются. В библиотеке хранится запись с путём, параметрами и миниатюрой.
Удаление убирает запись, сам файл на диске остаётся.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.ui.theme import DANGER
from ai_video_editor.ui.more_button import more_button
from ai_video_editor.core.formatting import format_duration, format_size
from ai_video_editor.core.importer import analyze_files, collect_media_files
from ai_video_editor.storage.db import LibraryItem
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.workers import TaskWorker

ALL_FOLDERS = None  # в списке папок: все материалы
UNFILED = 0  # в списке папок: без папки

CATEGORY_LABELS = {
    "": "Все категории",
    "source": "Исходные видео",
    "clip": "Готовые ролики",
    "audio": "Аудио",
    "image": "Изображения",
}
SORT_LABELS = {
    "added": "Сначала новые",
    "name": "По имени",
    "duration": "По длительности",
    "size": "По размеру",
}
CATEGORY_BY_KIND = {"video": "source", "audio": "audio", "image": "image"}


class LibraryPage(QWidget):
    open_in_editor = Signal(int)

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self._import_worker: TaskWorker | None = None
        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._current: LibraryItem | None = None

        # Левая колонка: папки.
        folders_title = QLabel("Папки")
        folders_title.setObjectName("subtitle")
        self.folder_list = QListWidget()
        self.folder_list.setObjectName("folders")
        self.folder_list.setMinimumWidth(150)
        self.folder_list.setMaximumWidth(220)
        self.folder_list.currentItemChanged.connect(lambda *_: self.refresh_items())
        self.new_folder_btn = QPushButton("Новая папка")
        self.new_folder_btn.setObjectName("primary")
        self.new_folder_btn.clicked.connect(self.create_folder)
        # Переименование и удаление выбранной папки — в одном меню.
        self.folder_more = more_button([
            ("Переименовать папку", self.rename_folder),
            None,
            ("Удалить папку", self.delete_folder),
        ], text="Папка ▾")
        self.rename_folder_btn = self.folder_more.action_map["Переименовать папку"]
        self.delete_folder_btn = self.folder_more.action_map["Удалить папку"]
        folder_buttons = QHBoxLayout()
        folder_buttons.addWidget(self.new_folder_btn, 1)
        folder_buttons.addWidget(self.folder_more)
        left = QVBoxLayout()
        left.addWidget(folders_title)
        left.addWidget(self.folder_list, 1)
        left.addLayout(folder_buttons)

        # Верх: поиск, фильтры, импорт.
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по названию")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda *_: self.refresh_items())
        self.category = QComboBox()
        for key, label in CATEGORY_LABELS.items():
            self.category.addItem(label, key)
        self.category.currentIndexChanged.connect(lambda *_: self.refresh_items())
        self.sort = QComboBox()
        for key, label in SORT_LABELS.items():
            self.sort.addItem(label, key)
        self.sort.currentIndexChanged.connect(lambda *_: self.refresh_items())
        self.import_btn = QPushButton("Импорт файлов…")
        self.import_btn.setObjectName("primary")
        self.import_btn.clicked.connect(self.import_files)
        self.import_status = QLabel("")
        self.import_status.setObjectName("hint")

        toolbar = FlowBox()
        toolbar.addWidget(self.search, 1)
        toolbar.addWidget(self.category)
        toolbar.addWidget(self.sort)
        toolbar.addWidget(self.import_btn)

        # Список материалов.
        self.items = QListWidget()
        self.items.setObjectName("items")
        self.items.setIconSize(QSize(128, 72))
        self.items.currentItemChanged.connect(self._on_selected)
        self.items.itemDoubleClicked.connect(lambda _item: self.play_selected())
        self.count_label = QLabel("")
        self.count_label.setObjectName("hint")

        # Правая колонка: предпросмотр и действия.
        self.video = QVideoWidget()
        self.video.setMinimumSize(240, 135)
        self._player.setVideoOutput(self.video)
        self.image = QLabel("Выберите файл")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumSize(240, 135)
        self.image.setWordWrap(True)
        self.details = QLabel("")
        self.details.setWordWrap(True)
        self.details.setObjectName("hint")
        self.play_btn = QPushButton("▶ Воспроизвести")
        self.play_btn.clicked.connect(self.toggle_play)
        self.editor_btn = QPushButton("Открыть в редакторе")
        self.editor_btn.setObjectName("primary")
        self.editor_btn.clicked.connect(self._send_to_editor)
        # Редкие действия с файлом — в «Ещё»; удаление из библиотеки отделено разделителем.
        self.item_more = more_button([
            ("Показать файл на диске", self.reveal_selected),
            ("Переименовать…", self.rename_selected),
            ("Переместить в папку…", self.move_selected),
            None,
            ("Убрать из библиотеки", self.remove_selected),
        ])
        self.open_folder_btn = self.item_more.action_map["Показать файл на диске"]
        self.rename_btn = self.item_more.action_map["Переименовать…"]
        self.move_btn = self.item_more.action_map["Переместить в папку…"]
        self.remove_btn = self.item_more.action_map["Убрать из библиотеки"]
        self.preview_stack = QWidget()
        preview_layout = QVBoxLayout(self.preview_stack)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.addWidget(self.video, 1)
        preview_layout.addWidget(self.image, 1)
        self.video.setVisible(False)
        self._player.playbackStateChanged.connect(self._on_playback_state)

        actions = QHBoxLayout()
        actions.addWidget(self.play_btn)
        actions.addWidget(self.editor_btn, 1)
        actions.addWidget(self.item_more)

        right = QVBoxLayout()
        right.addWidget(self.preview_stack, 3)
        right.addWidget(self.details)
        right.addLayout(actions)
        right.addStretch(1)

        body = QHBoxLayout()
        body.addLayout(left)
        middle = QVBoxLayout()
        middle.addWidget(self.items, 1)
        middle.addWidget(self.count_label)
        body.addLayout(middle, 2)
        body.addLayout(right, 2)

        title = QLabel("Библиотека")
        title.setObjectName("title")
        hint = QLabel("Файлы остаются на своих местах. Библиотека хранит ссылки, папки и параметры. Удаление из библиотеки не трогает файлы на диске.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addWidget(toolbar)
        layout.addWidget(self.import_status)
        layout.addLayout(body, 1)

        self.refresh()

    # Данные

    def refresh(self) -> None:
        """Перечитывает папки и список материалов из базы."""
        current = self.folder_list.currentItem()
        selected = current.data(Qt.ItemDataRole.UserRole) if current else ALL_FOLDERS
        self.folder_list.blockSignals(True)
        self.folder_list.clear()
        self._add_folder_row("Все материалы", ALL_FOLDERS)
        self._add_folder_row("Без папки", UNFILED)
        for folder in self.ctx.db.list_library_folders():
            self._add_folder_row(folder.name, folder.id)
        self.folder_list.blockSignals(False)
        index = self._folder_row_for(selected)
        self.folder_list.setCurrentRow(index if index is not None else 0)
        self.refresh_items()
        self._update_folder_buttons()

    def _add_folder_row(self, label: str, value: int | None) -> None:
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, value)
        self.folder_list.addItem(item)

    def _folder_row_for(self, value: int | None) -> int | None:
        for i in range(self.folder_list.count()):
            if self.folder_list.item(i).data(Qt.ItemDataRole.UserRole) == value:
                return i
        return None

    def _selected_folder(self) -> int | None:
        item = self.folder_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ALL_FOLDERS

    def refresh_items(self) -> None:
        folder = self._selected_folder()
        category = self.category.currentData() or None
        sort = self.sort.currentData() or "added"
        found = self.ctx.db.list_library(folder_id=folder, category=category,
                                         search=self.search.text(), sort=sort)
        previous = self._current.id if self._current else None
        self.items.blockSignals(True)
        self.items.clear()
        select_row = None
        for row, item in enumerate(found):
            entry = QListWidgetItem(self._item_label(item))
            entry.setData(Qt.ItemDataRole.UserRole, item.id)
            if item.thumb_path and Path(item.thumb_path).exists():
                entry.setIcon(QIcon(QPixmap(item.thumb_path)))
            self.items.addItem(entry)
            if item.id == previous:
                select_row = row
        self.items.blockSignals(False)
        self.count_label.setText(f"Материалов: {len(found)}")
        if select_row is not None:
            self.items.setCurrentRow(select_row)
        else:
            self.items.setCurrentRow(-1)
            self._show_item(None)

    def _item_label(self, item: LibraryItem) -> str:
        parts = [CATEGORY_LABELS.get(item.category, item.category)]
        if item.kind != "image":
            parts.append(format_duration(item.duration))
        if item.width and item.height:
            parts.append(f"{item.width}×{item.height}")
        return f"{item.name}\n" + "  ·  ".join(parts)

    def _on_selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        item_id = current.data(Qt.ItemDataRole.UserRole) if current else None
        self._show_item(self.ctx.db.get_library_item(int(item_id)) if item_id is not None else None)

    def _show_item(self, item: LibraryItem | None) -> None:
        self._current = item
        self._player.stop()
        has = item is not None
        for btn in (self.play_btn, self.open_folder_btn, self.rename_btn, self.move_btn, self.remove_btn,
                    self.editor_btn):
            btn.setEnabled(has)
        self.item_more.setEnabled(has)
        if item is None:
            self.details.setText("Выберите материал в списке. Двойной клик запускает предпросмотр.")
            self.image.setText("Выберите файл")
            self._show_preview("image")
            return
        exists = Path(item.path).exists()
        lines = [
            f"<b>{item.name}</b>",
            f"Путь: {item.path}",
            f"Категория: {CATEGORY_LABELS.get(item.category, item.category)}",
            f"Размер: {format_size(item.size_bytes)}" if item.size_bytes else "",
        ]
        if item.kind != "image":
            lines.append(f"Длительность: {format_duration(item.duration)}")
        if item.width and item.height:
            lines.append(f"Разрешение: {item.width}×{item.height}" + (f", {item.fps:g} FPS" if item.fps else ""))
        if not exists:
            lines.append(f"<span style='color:{DANGER}'>Файл не найден на диске. Переместите его обратно или уберите запись.</span>")
        self.details.setText("<br>".join(line for line in lines if line))
        self.play_btn.setEnabled(exists)
        if item.kind == "image":
            self._show_preview("image")
            pixmap = QPixmap(item.path) if exists else QPixmap()
            if pixmap.isNull():
                self.image.setText("Не удалось открыть изображение")
            else:
                self.image.setPixmap(pixmap.scaled(QSize(640, 360), Qt.AspectRatioMode.KeepAspectRatio,
                                                   Qt.TransformationMode.SmoothTransformation))
        else:
            self._show_preview("video")

    def _show_preview(self, mode: str) -> None:
        self.video.setVisible(mode == "video")
        self.image.setVisible(mode == "image")

    # Папки

    def _update_folder_buttons(self) -> None:
        is_real = self._selected_folder() not in (ALL_FOLDERS, UNFILED)
        self.rename_folder_btn.setEnabled(is_real)
        self.delete_folder_btn.setEnabled(is_real)

    def create_folder(self) -> None:
        name, ok = QInputDialog.getText(self, "Новая папка", "Название папки:")
        name = name.strip()
        if not ok or not name:
            return
        folder_id = self.ctx.db.create_library_folder(name)
        self.refresh()
        row = self._folder_row_for(folder_id)
        if row is not None:
            self.folder_list.setCurrentRow(row)

    def rename_folder(self) -> None:
        folder = self._selected_folder()
        if folder in (ALL_FOLDERS, UNFILED):
            return
        current = self.folder_list.currentItem().text()
        name, ok = QInputDialog.getText(self, "Переименовать папку", "Название папки:", text=current)
        name = name.strip()
        if ok and name:
            self.ctx.db.rename_library_folder(folder, name)
            self.refresh()

    def delete_folder(self) -> None:
        folder = self._selected_folder()
        if folder in (ALL_FOLDERS, UNFILED):
            return
        answer = QMessageBox.question(
            self,
            "Удалить папку",
            "Удалить папку из библиотеки?\nМатериалы из неё попадут в «Без папки». Файлы на диске останутся.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.ctx.db.delete_library_folder(folder)
            self.folder_list.setCurrentRow(0)
            self.refresh()

    # Материалы

    def _selected_item(self) -> LibraryItem | None:
        return self._current

    def import_files(self) -> None:
        if self._import_worker is not None:
            return
        if not self.ctx.tools_ready:
            QMessageBox.warning(self, "Импорт", "Не найден ffmpeg или ffprobe. Проверьте установку в настройках.")
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "Импорт в библиотеку", "", "Медиа (*.mp4 *.mov *.mkv *.webm *.avi *.mp3 *.wav *.m4a *.aac *.flac *.ogg *.png *.jpg *.jpeg *.webp *.bmp *.gif);;Все файлы (*)")
        if not paths:
            return
        self._start_import(paths, category_override=None)

    def add_paths(self, paths: list[str], category: str | None = None) -> None:
        """Публичный вход для других разделов: добавить готовые файлы (например, ролики)."""
        if paths:
            self._start_import(paths, category_override=category)

    def _start_import(self, paths: list[str], category_override: str | None) -> None:
        if self._import_worker is not None or not self.ctx.tools_ready:
            return
        ffprobe, ffmpeg, thumbs = self.ctx.ffprobe, self.ctx.ffmpeg, self.ctx.thumbs_dir
        files, skipped = collect_media_files(paths)
        existing = {p for p in (f.path for f in self.ctx.db.list_library()) if p}
        files = [f for f in files if str(f) not in existing]

        def job(report, cancel):
            if not files:
                return [], skipped
            return analyze_files(files, ffprobe, ffmpeg, thumbs, report=report, cancel=cancel)

        worker = TaskWorker(job, self)
        worker.progress.connect(lambda fraction, text: self.import_status.setText(f"Импорт: {text}"))
        worker.succeeded.connect(lambda result: self._on_imported(result, category_override))
        worker.failed.connect(lambda msg: self.import_status.setText(f"Импорт не удался: {msg}"))
        worker.finished.connect(self._on_import_finished)
        self._import_worker = worker
        self.import_btn.setEnabled(False)
        self.import_status.setText("Импорт…")
        worker.start()

    def _on_imported(self, result: object, category_override: str | None) -> None:
        analyzed, errors = result  # type: ignore[misc]
        folder = self._selected_folder()
        folder_id = folder if folder not in (ALL_FOLDERS, UNFILED) else None
        added = 0
        for entry in analyzed:
            category = category_override or CATEGORY_BY_KIND.get(entry.info.kind, "source")
            size = Path(entry.info.path).stat().st_size if Path(entry.info.path).exists() else 0
            if self.ctx.db.add_library_item(entry.info, category, entry.thumb_path, size, folder_id) is not None:
                added += 1
        message = f"Добавлено: {added}"
        if errors:
            message += f". Не удалось прочитать: {len(errors)}"
        self.import_status.setText(message)
        self.refresh()

    def _on_import_finished(self) -> None:
        self._import_worker = None
        self.import_btn.setEnabled(True)

    def toggle_play(self) -> None:
        item = self._selected_item()
        if item is None or item.kind == "image":
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            return
        if self._player.source().toLocalFile() != item.path:
            self._player.setSource(QUrl.fromLocalFile(item.path))
        self._player.play()

    def play_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        if item.kind == "image":
            return
        self._player.stop()
        self._player.setSource(QUrl.fromLocalFile(item.path))
        self._player.play()

    def _on_playback_state(self, state) -> None:
        self.play_btn.setText("❚❚ Пауза" if state == QMediaPlayer.PlaybackState.PlayingState else "▶ Воспроизвести")

    def reveal_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        target = Path(item.path)
        if not target.exists():
            QMessageBox.warning(self, "Файл не найден", f"Файл отсутствует на диске:\n{item.path}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent)))

    def rename_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        name, ok = QInputDialog.getText(self, "Переименовать", "Название в библиотеке:", text=item.name)
        name = name.strip()
        if ok and name:
            self.ctx.db.rename_library_item(item.id, name)
            self.refresh_items()

    def move_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        folders = self.ctx.db.list_library_folders()
        labels = ["Без папки"] + [f.name for f in folders]
        current = 0
        if item.folder_id is not None:
            for i, folder in enumerate(folders, start=1):
                if folder.id == item.folder_id:
                    current = i
        choice, ok = QInputDialog.getItem(self, "Переместить", "Папка:", labels, current, False)
        if not ok:
            return
        index = labels.index(choice)
        target = None if index == 0 else folders[index - 1].id
        self.ctx.db.move_library_item(item.id, target)
        self.refresh_items()

    def remove_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        answer = QMessageBox.question(
            self,
            "Убрать из библиотеки",
            f"Убрать «{item.name}» из библиотеки?\nФайл на диске останется.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._player.stop()
            self.ctx.db.remove_library_item(item.id)
            self.refresh_items()

    def _send_to_editor(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        if not Path(item.path).exists():
            QMessageBox.warning(self, "Файл не найден", f"Файл отсутствует на диске:\n{item.path}")
            return
        self._player.stop()
        self.open_in_editor.emit(item.id)

    def shutdown(self) -> None:
        self._player.stop()
        if self._import_worker is not None:
            self._import_worker.request_cancel()
            self._import_worker.wait(15000)
