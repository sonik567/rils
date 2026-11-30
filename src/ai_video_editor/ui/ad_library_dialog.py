"""Окно «Библиотека шаблонов»: добавить, переименовать, дублировать, удалить, открыть."""
from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ai_video_editor.core.ad_library import AdLibrary, AdLibraryError
from ai_video_editor.ui.theme import MUTED

PICK_FILTER = ("Картинка, GIF или видео (*.png *.jpg *.jpeg *.webp *.bmp *.gif "
               "*.mp4 *.mov *.m4v *.webm *.mkv)")
KIND_TITLES = {"image": "картинка", "video": "видео", "animated": "GIF"}


def _describe(item) -> str:
    parts = [KIND_TITLES.get(item.kind, item.kind)]
    if item.kind == "video":
        parts.append(f"{item.duration:.1f} с")
    if item.width and item.height:
        parts.append(f"{item.width}×{item.height}")
    parts.append(f"добавлен {item.added[:10]}")
    return f"{item.name}   ·   " + " · ".join(parts)


class AdLibraryDialog(QDialog):
    def __init__(self, library: AdLibrary, ffprobe: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Библиотека шаблонов")
        self.resize(640, 460)
        self.library = library
        self.ffprobe = ffprobe

        intro = QLabel("Материалы добавляются один раз и доступны в любых проектах. "
                       "Удаление не затрагивает уже готовые ролики.")
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {MUTED};")
        self.list = QListWidget()
        self.empty = QLabel("Шаблонов пока нет. Добавьте картинку, GIF или видео.")
        self.empty.setStyleSheet(f"color: {MUTED};")

        self.add_btn = QPushButton("Добавить…")
        self.add_btn.setObjectName("primary")
        self.rename_btn = QPushButton("Переименовать…")
        self.copy_btn = QPushButton("Дублировать")
        self.open_btn = QPushButton("Открыть файл")
        self.delete_btn = QPushButton("Удалить")
        self.delete_btn.setObjectName("danger")
        self.close_btn = QPushButton("Закрыть")
        self.add_btn.clicked.connect(self._add)
        self.rename_btn.clicked.connect(self._rename)
        self.copy_btn.clicked.connect(self._duplicate)
        self.open_btn.clicked.connect(self._open)
        self.delete_btn.clicked.connect(self._delete)
        self.close_btn.clicked.connect(self.accept)

        buttons = QHBoxLayout()
        for btn in (self.add_btn, self.rename_btn, self.copy_btn, self.open_btn):
            buttons.addWidget(btn)
        buttons.addStretch(1)
        buttons.addWidget(self.delete_btn)
        buttons.addWidget(self.close_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.empty)
        layout.addLayout(buttons)
        self.list.currentItemChanged.connect(lambda *_: self._sync())
        self._reload()

    # Список ---------------------------------------------------------------------

    def _reload(self, select: str | None = None) -> None:
        self.list.clear()
        for item in self.library.list():
            row = QListWidgetItem(_describe(item))
            row.setData(256, item.id)  # Qt.UserRole
            self.list.addItem(row)
            if select == item.id:
                self.list.setCurrentItem(row)
        self.empty.setVisible(self.list.count() == 0)
        self._sync()

    def _current_id(self) -> str | None:
        row = self.list.currentItem()
        return row.data(256) if row is not None else None

    def _sync(self) -> None:
        has = self._current_id() is not None
        for btn in (self.rename_btn, self.copy_btn, self.open_btn, self.delete_btn):
            btn.setEnabled(has)

    def _fail(self, exc: Exception) -> None:
        QMessageBox.warning(self, "Библиотека шаблонов", str(exc))

    # Действия -------------------------------------------------------------------

    def _add(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Добавить шаблон", "", PICK_FILTER)
        last = None
        for path in paths:
            try:
                last = self.library.add(path, self.ffprobe).id
            except AdLibraryError as exc:
                self._fail(exc)
        if last is not None:
            self._reload(select=last)

    def _rename(self) -> None:
        template_id = self._current_id()
        item = self.library.get(template_id) if template_id else None
        if item is None:
            return
        name, ok = QInputDialog.getText(self, "Переименовать", "Название шаблона:", text=item.name)
        if ok:
            try:
                self.library.rename(template_id, name)
            except AdLibraryError as exc:
                self._fail(exc)
            self._reload(select=template_id)

    def _duplicate(self) -> None:
        template_id = self._current_id()
        if template_id is None:
            return
        try:
            copy = self.library.duplicate(template_id)
        except AdLibraryError as exc:
            self._fail(exc)
            return
        self._reload(select=copy.id)

    def _open(self) -> None:
        template_id = self._current_id()
        item = self.library.get(template_id) if template_id else None
        if item is None:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(item.file))

    def _delete(self) -> None:
        template_id = self._current_id()
        item = self.library.get(template_id) if template_id else None
        if item is None:
            return
        answer = QMessageBox.question(self, "Удалить шаблон",
                                      f"Удалить «{item.name}» из библиотеки?\nГотовые ролики не изменятся.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.library.delete(template_id)
        except AdLibraryError as exc:
            self._fail(exc)
        self._reload()
