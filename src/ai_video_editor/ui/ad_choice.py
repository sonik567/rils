"""Выбор рекламного шаблона для любого способа создания ролика.

Виджет показывает три варианта: без рекламы, по умолчанию, конкретный шаблон. Значение
передаётся в core.ad_templates.AdTemplateStore.resolve() в момент сборки ролика.
"""
from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QWidget

from ai_video_editor.core.ad_templates import NONE, AdTemplateStore
from ai_video_editor.core.overlay import OverlayTemplate


class AdChoice(QWidget):
    def __init__(self, store: AdTemplateStore, label: str = "Рекламный шаблон:", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.store = store
        self.combo = QComboBox()
        self.combo.setMinimumWidth(120)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel(label))
        row.addWidget(self.combo, 1)
        self.refresh()

    def refresh(self) -> None:
        current = self.combo.currentData() or NONE
        self.combo.blockSignals(True)
        self.combo.clear()
        for key, title in self.store.choices():
            self.combo.addItem(title, key)
        index = self.combo.findData(current)
        self.combo.setCurrentIndex(index if index >= 0 else 0)
        self.combo.blockSignals(False)

    def choice(self) -> str:
        return str(self.combo.currentData() or NONE)

    def template(self) -> OverlayTemplate | None:
        """Шаблон для сборки. Ошибка выбора (шаблон удалён) поднимается как AdTemplateError."""
        return self.store.resolve(self.choice())
