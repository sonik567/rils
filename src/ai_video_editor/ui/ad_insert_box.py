"""Блок «Реклама в роликах»: выбор шаблона из библиотеки. По умолчанию реклама выключена.

Файлы в проект не загружаются повторно: выбирается готовый шаблон из библиотеки Rils.
Удалённый из библиотеки шаблон не ломает блок: появляется понятное сообщение.
"""
from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout

from ai_video_editor.app_platform.paths import data_dir
from ai_video_editor.core.ad_insert import AdError, AdSettings
from ai_video_editor.core.ad_library import AdLibrary
from ai_video_editor.ui.ad_library_dialog import AdLibraryDialog
from ai_video_editor.ui.collapsible import CollapsibleSection, db_store
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.theme import WARNING

SETTINGS_KEY = "ad_insert"
NONE_LABEL_BANNER = "Без баннера"
NONE_LABEL_MIDROLL = "Без вставки"


class AdInsertBox(QGroupBox):
    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__("Реклама в роликах", parent)
        self.ctx = ctx
        self.library = AdLibrary(data_dir() / "ad_library")
        saved = self._load()
        self._banner_id = str(saved.get("banner_id", ""))
        self._midroll_id = str(saved.get("midroll_id", ""))

        self.banner_combo = QComboBox()
        self.midroll_combo = QComboBox()
        self.banner_combo.currentIndexChanged.connect(lambda *_: self._on_choice())
        self.midroll_combo.currentIndexChanged.connect(lambda *_: self._on_choice())
        self.manage_btn = QPushButton("Библиотека шаблонов…")
        self.manage_btn.clicked.connect(self._open_library)
        self.warn = QLabel("")
        self.warn.setObjectName("warn")
        self.warn.setWordWrap(True)
        self.warn.setVisible(False)

        self.banner_share = QSpinBox()
        self.banner_share.setRange(5, 30)
        self.banner_share.setSuffix(" % высоты кадра")
        self.banner_share.setValue(int(round(float(saved.get("banner_share", 0.12)) * 100)))
        self.midroll_seconds = QSpinBox()
        self.midroll_seconds.setRange(1, 30)
        self.midroll_seconds.setSuffix(" с")
        self.midroll_seconds.setValue(int(round(float(saved.get("midroll_seconds", 5.0)))))
        self.midroll_share = QSpinBox()
        self.midroll_share.setRange(20, 100)
        self.midroll_share.setSuffix(" % ширины кадра")
        self.midroll_share.setValue(int(round(float(saved.get("midroll_share", 0.8)) * 100)))
        for widget in (self.banner_share, self.midroll_seconds, self.midroll_share):
            widget.valueChanged.connect(lambda *_: self._save())

        form = QFormLayout(self)
        form.addRow("Баннер внизу:", self.banner_combo)
        form.addRow("Вставка в середину:", self.midroll_combo)
        form.addRow(self.manage_btn)
        form.addRow(self.warn)
        load, save = db_store(ctx.db)
        advanced = CollapsibleSection("Дополнительно", "ads.advanced", load=load, save=save)
        advanced_form = QFormLayout()
        advanced_form.addRow("Высота баннера:", self.banner_share)
        advanced_form.addRow("Показ картинки-рекламы:", self.midroll_seconds)
        advanced_form.addRow("Ширина вставки:", self.midroll_share)
        advanced.add_layout(advanced_form)
        form.addRow(advanced)
        hint = QLabel("Баннер и вставка ставятся на все ролики. Субтитры поднимаются над баннером. "
                      "Во время вставки главное видео стоит на последнем кадре, реклама показывается поверх него.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        form.addRow(hint)
        self.refresh()

    # Шаблоны ---------------------------------------------------------------------

    def refresh(self) -> None:
        """Список шаблонов из библиотеки. Вызывается при открытии и после изменений библиотеки."""
        templates = self.library.list()
        self._fill(self.banner_combo, NONE_LABEL_BANNER, templates, self._banner_id)
        self._fill(self.midroll_combo, NONE_LABEL_MIDROLL, templates, self._midroll_id)
        missing = [tid for tid in (self._banner_id, self._midroll_id)
                   if tid and self.library.get(tid) is None]
        self.warn.setText("Выбранный шаблон удалён из библиотеки. Выберите другой или отключите рекламу."
                          if missing else "")
        self.warn.setVisible(bool(missing))

    def _fill(self, combo: QComboBox, none_label: str, templates, selected: str) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(none_label, "")
        for item in templates:
            combo.addItem(item.name, item.id)
        index = combo.findData(selected) if selected else 0
        combo.setCurrentIndex(max(index, 0))
        combo.blockSignals(False)

    def _open_library(self) -> None:
        dialog = AdLibraryDialog(self.library, self.ctx.ffprobe or "ffprobe", self)
        dialog.exec()
        self.refresh()

    def _on_choice(self) -> None:
        self._banner_id = str(self.banner_combo.currentData() or "")
        self._midroll_id = str(self.midroll_combo.currentData() or "")
        self._save()
        self.refresh()

    # Значения ----------------------------------------------------------------

    def settings(self) -> AdSettings:
        """Настройки для рендера. Выбранный шаблон, которого уже нет в библиотеке, — понятная ошибка."""
        return AdSettings(
            banner=self._path_for(self._banner_id, "баннера"),
            banner_share=self.banner_share.value() / 100,
            midroll=self._path_for(self._midroll_id, "вставки"),
            midroll_seconds=float(self.midroll_seconds.value()),
            midroll_share=self.midroll_share.value() / 100,
        )

    def _path_for(self, template_id: str, what: str) -> str:
        if not template_id:
            return ""
        path = self.library.path_of(template_id)
        if path is None:
            raise AdError(f"Шаблон {what} удалён из библиотеки. Выберите другой или отключите рекламу.")
        return str(path)

    # Память -------------------------------------------------------------------

    def _load(self) -> dict:
        try:
            value = self.ctx.db.get_setting(SETTINGS_KEY, {})
        except Exception:  # noqa: BLE001 — настройки не должны мешать открыть страницу
            return {}
        return value if isinstance(value, dict) else {}

    def _save(self) -> None:
        data = {
            "banner_id": self._banner_id,
            "midroll_id": self._midroll_id,
            "banner_share": self.banner_share.value() / 100,
            "midroll_seconds": float(self.midroll_seconds.value()),
            "midroll_share": self.midroll_share.value() / 100,
        }
        try:
            self.ctx.db.set_setting(SETTINGS_KEY, data)
        except Exception:  # noqa: BLE001 — выбор останется до закрытия программы
            pass
