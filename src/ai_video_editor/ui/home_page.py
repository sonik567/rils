"""Главная: создание проекта и список существующих."""
from __future__ import annotations

from PySide6.QtCore import QStandardPaths, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.ui.context import AppContext


def _default_export_folder() -> str:
    movies = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
    return movies or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.HomeLocation)


class HomePage(QWidget):
    project_opened = Signal(int)

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx

        title = QLabel("Проекты")
        title.setObjectName("title")
        self.new_button = QPushButton("Новый проект")
        self.new_button.setObjectName("primary")
        self.new_button.clicked.connect(self.create_project)

        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.new_button)

        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self._open_item)

        self.open_button = QPushButton("Открыть")
        self.open_button.clicked.connect(lambda: self._open_item(self.list.currentItem()))
        self.delete_button = QPushButton("Удалить проект")
        self.delete_button.setObjectName("danger")
        self.delete_button.clicked.connect(self.delete_selected)

        actions = FlowBox()
        actions.addWidget(self.open_button)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)

        hint = QLabel("Проект хранит материалы, таймлайн и настройки экспорта. Всё сохраняется автоматически.")
        hint.setObjectName("hint")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addLayout(header)
        layout.addWidget(hint)
        layout.addWidget(self.list, 1)
        layout.addWidget(actions)

        self.refresh()

    def refresh(self) -> None:
        self.list.clear()
        for project in self.ctx.db.list_projects():
            item = QListWidgetItem(f"{project.name}\n{project.folder}    ·    изменён {project.updated_at[:16].replace('T', ' ')}")
            item.setData(Qt.ItemDataRole.UserRole, project.id)
            self.list.addItem(item)
        has_items = self.list.count() > 0
        self.open_button.setEnabled(has_items)
        self.delete_button.setEnabled(has_items)

    def create_project(self) -> None:
        name, ok = QInputDialog.getText(self, "Новый проект", "Название проекта:", text="Новый ролик")
        name = name.strip()
        if not ok or not name:
            return
        project_id = self.ctx.db.create_project(name, _default_export_folder())
        self.refresh()
        self.project_opened.emit(project_id)

    def _open_item(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        self.project_opened.emit(int(item.data(Qt.ItemDataRole.UserRole)))

    def delete_selected(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        name = item.text().splitlines()[0]
        answer = QMessageBox.question(
            self,
            "Удалить проект",
            f"Удалить проект «{name}»?\nИсходные файлы и готовые ролики на диске останутся.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.ctx.db.delete_project(int(item.data(Qt.ItemDataRole.UserRole)))
            self.refresh()
