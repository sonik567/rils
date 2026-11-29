"""Ручная правка слов и их таймингов для одного момента."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.core import subtitles as subs


class WordEditorDialog(QDialog):
    """Таблица слов: текст и время начала/конца. Сохраняется только валидный результат."""

    def __init__(self, words: list[dict], start: float, end: float, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Редактирование субтитров")
        self.resize(460, 520)
        self._start, self._end = start, end
        self._reset = False
        self.result_words: list[dict] | None = None

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Слово", "Начало, с", "Конец, с"])
        self.table.horizontalHeader().setStretchLastSection(True)
        for word in words:
            self._append_row(word)

        hint = QLabel(
            f"Окно момента: {start:.2f}–{end:.2f} с. Слова должны идти по порядку "
            "и не выходить за окно. Пустое слово удаляется."
        )
        hint.setWordWrap(True)
        add_btn = QPushButton("Добавить слово")
        add_btn.clicked.connect(lambda: self._append_row({"word": "", "start": start, "end": start + 0.3}))
        del_btn = QPushButton("Удалить строку")
        del_btn.clicked.connect(self._delete_row)
        reset_btn = QPushButton("Вернуть из транскрипта")
        reset_btn.clicked.connect(self._reset_to_transcript)
        save_btn = QPushButton("Сохранить")
        save_btn.setObjectName("primary")
        save_btn.clicked.connect(self._save)
        cancel_btn = QPushButton("Отмена")
        cancel_btn.clicked.connect(self.reject)

        tools = FlowBox()
        tools.addWidget(add_btn)
        tools.addWidget(del_btn)
        tools.addStretch(1)
        tools.addWidget(reset_btn)
        buttons = FlowBox()
        buttons.addStretch(1)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(save_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addWidget(self.table, 1)
        layout.addWidget(tools)
        layout.addWidget(buttons)

    @property
    def reset_requested(self) -> bool:
        return self._reset

    def _append_row(self, word: dict) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(str(word.get("word", ""))))
        self.table.setItem(row, 1, QTableWidgetItem(f"{float(word.get('start', 0.0)):.2f}"))
        self.table.setItem(row, 2, QTableWidgetItem(f"{float(word.get('end', 0.0)):.2f}"))
        self.table.item(row, 0).setTextAlignment(Qt.AlignmentFlag.AlignLeft)

    def _delete_row(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            self.table.removeRow(row)

    def _collect(self) -> list[dict]:
        words = []
        for row in range(self.table.rowCount()):
            text_item = self.table.item(row, 0)
            s_item, e_item = self.table.item(row, 1), self.table.item(row, 2)
            token = text_item.text().strip() if text_item else ""
            if not token:
                continue
            try:
                start = float(s_item.text().replace(",", "."))
                end = float(e_item.text().replace(",", "."))
            except (AttributeError, ValueError):
                raise ValueError(f"Строка {row + 1}: время должно быть числом, например 12.50") from None
            words.append({"word": token, "start": start, "end": end})
        return words

    def _save(self) -> None:
        try:
            self.result_words = subs.validate_words(self._collect(), self._start, self._end)
        except ValueError as exc:
            QMessageBox.warning(self, "Проверьте слова", str(exc))
            return
        self.accept()

    def _reset_to_transcript(self) -> None:
        self._reset = True
        self.result_words = None
        self.accept()
