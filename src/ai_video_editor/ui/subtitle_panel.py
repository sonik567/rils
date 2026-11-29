"""Панель настроек субтитров для роликов. Значения читаются через style()."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QSpinBox,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.core import subtitles as subs

# Подписи для цветов подсветки (ключи — из engine.subtitles.ACCENT_PALETTE).
DEFAULT_PRESET = "classic"

HIGHLIGHT_LABELS = {
    "yellow": "Жёлтый", "gold": "Золотой", "orange": "Оранжевый", "pink": "Розовый",
    "mint": "Мятный", "lime": "Лаймовый", "cyan": "Голубой", "blue": "Синий",
}


class SubtitlePanel(QGroupBox):
    changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__("Субтитры", parent)
        self._loading = False

        self.enabled_box = QCheckBox("Добавлять субтитры с подсветкой слов")
        self.enabled_box.setChecked(True)

        self.preset_combo = QComboBox()
        for key, info in subs.PRESETS.items():
            self.preset_combo.addItem(info["label"], key)

        self.font_combo = QComboBox()
        from ai_video_editor.engine import subtitles as engine_subtitles

        for item in engine_subtitles.fonts_payload():
            self.font_combo.addItem(item["label"], item["key"])

        self.size_spin = QSpinBox()
        self.size_spin.setRange(60, 200)

        self.text_color_combo = QComboBox()
        for label, hex_color in subs.TEXT_COLORS.items():
            self.text_color_combo.addItem(label, hex_color)

        self.highlight_combo = QComboBox()
        for key, label in HIGHLIGHT_LABELS.items():
            self.highlight_combo.addItem(label, key)

        self.outline_spin = QSpinBox()
        self.outline_spin.setRange(0, 20)
        self.shadow_spin = QSpinBox()
        self.shadow_spin.setRange(0, 10)

        self.position_combo = QComboBox()
        for key, label in subs.POSITIONS.items():
            self.position_combo.addItem(label, key)

        self.speed_combo = QComboBox()
        for key, label in subs.SPEEDS.items():
            self.speed_combo.addItem(label, key)

        self.uppercase_box = QCheckBox("Заглавные буквы")

        form = QFormLayout(self)
        form.addRow(self.enabled_box)
        form.addRow("Пресет:", self.preset_combo)
        form.addRow("Шрифт:", self.font_combo)
        form.addRow("Размер:", self.size_spin)
        form.addRow("Цвет текста:", self.text_color_combo)
        form.addRow("Цвет подсветки:", self.highlight_combo)
        form.addRow("Обводка / тень:", self._pair(self.outline_spin, self.shadow_spin))
        form.addRow("Положение:", self.position_combo)
        form.addRow("Темп:", self.speed_combo)
        form.addRow(self.uppercase_box)

        self.preset_combo.currentIndexChanged.connect(self._apply_preset)
        for widget in (self.enabled_box, self.font_combo, self.size_spin, self.text_color_combo,
                       self.highlight_combo, self.outline_spin, self.shadow_spin, self.position_combo,
                       self.speed_combo, self.uppercase_box):
            signal = getattr(widget, "toggled", None) if isinstance(widget, QCheckBox) else None
            if signal is not None:
                signal.connect(self._emit)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._emit)
            else:
                widget.valueChanged.connect(self._emit)

        self._apply_style(subs.preset_style(str(self.preset_combo.currentData() or DEFAULT_PRESET)))

    @staticmethod
    def _pair(first, second) -> QWidget:
        holder = FlowBox()  # при узкой панели пара переносится, а не растягивает страницу
        holder.addWidget(first)
        holder.addWidget(second)
        return holder

    def _emit(self, *_args) -> None:
        if not self._loading:
            self.changed.emit()

    def _apply_preset(self, *_args) -> None:
        key = self.preset_combo.currentData()
        if not key or self._loading:
            return
        enabled = self.enabled_box.isChecked()
        self._apply_style(subs.preset_style(key, enabled=enabled))
        self.changed.emit()

    def _apply_style(self, style: subs.SubtitleStyle) -> None:
        self._loading = True
        try:
            self.enabled_box.setChecked(style.enabled)
            self._set_combo(self.font_combo, style.font)
            self.size_spin.setValue(style.size)
            self._set_combo(self.text_color_combo, style.text_color)
            self._set_combo(self.highlight_combo, style.highlight)
            self.outline_spin.setValue(style.outline)
            self.shadow_spin.setValue(style.shadow)
            self._set_combo(self.position_combo, style.position)
            self._set_combo(self.speed_combo, style.speed)
            self.uppercase_box.setChecked(style.uppercase)
        finally:
            self._loading = False

    @staticmethod
    def _set_combo(combo: QComboBox, data) -> None:
        index = combo.findData(data)
        if index >= 0:
            combo.setCurrentIndex(index)

    def style(self) -> subs.SubtitleStyle:
        """Текущие настройки. Пресет здесь только метка: значения берутся из контролов."""
        return subs.SubtitleStyle(
            enabled=self.enabled_box.isChecked(),
            preset=str(self.preset_combo.currentData() or "classic"),
            font=str(self.font_combo.currentData() or "montserrat"),
            size=int(self.size_spin.value()),
            text_color=str(self.text_color_combo.currentData() or "#FFFFFF"),
            highlight=str(self.highlight_combo.currentData() or "yellow"),
            outline=int(self.outline_spin.value()),
            shadow=int(self.shadow_spin.value()),
            position=str(self.position_combo.currentData() or "bottom"),
            uppercase=self.uppercase_box.isChecked(),
            speed=str(self.speed_combo.currentData() or "normal"),
        )
