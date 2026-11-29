"""Блок «Реклама в роликах»: баннер внизу и вставка в середину. Выбранные файлы запоминаются."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
)

from ai_video_editor.core.ad_insert import AdSettings
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.more_button import more_button

SETTINGS_KEY = "ad_insert"
PICK_FILTER = ("Картинка, GIF или видео (*.png *.jpg *.jpeg *.webp *.bmp *.gif "
               "*.mp4 *.mov *.m4v *.webm *.mkv)")


class AdInsertBox(QGroupBox):
    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__("Реклама в роликах", parent)
        self.ctx = ctx
        saved = self._load()
        self._banner = str(saved.get("banner", ""))
        self._midroll = str(saved.get("midroll", ""))

        self.banner_label = QLineEdit()
        self.banner_label.setReadOnly(True)
        self.banner_label.setPlaceholderText("Не выбран")
        self.banner_menu = more_button([
            ("Выбрать файл…", self._pick_banner),
            ("Убрать баннер", self._clear_banner),
        ], text="Файл ▾")
        self.banner_share = QSpinBox()
        self.banner_share.setRange(5, 30)
        self.banner_share.setSuffix(" % высоты кадра")
        self.banner_share.setValue(int(round(float(saved.get("banner_share", 0.12)) * 100)))

        self.midroll_label = QLineEdit()
        self.midroll_label.setReadOnly(True)
        self.midroll_label.setPlaceholderText("Не выбрана")
        self.midroll_menu = more_button([
            ("Выбрать файл…", self._pick_midroll),
            ("Убрать вставку", self._clear_midroll),
        ], text="Файл ▾")
        self.midroll_seconds = QSpinBox()
        self.midroll_seconds.setRange(1, 30)
        self.midroll_seconds.setSuffix(" с")
        self.midroll_seconds.setValue(int(round(float(saved.get("midroll_seconds", 5.0)))))
        self.midroll_share = QSpinBox()
        self.midroll_share.setRange(20, 100)
        self.midroll_share.setSuffix(" % ширины кадра")
        self.midroll_share.setValue(int(round(float(saved.get("midroll_share", 0.8)) * 100)))

        banner_row = QHBoxLayout()
        banner_row.addWidget(self.banner_label, 1)
        banner_row.addWidget(self.banner_menu)
        midroll_row = QHBoxLayout()
        midroll_row.addWidget(self.midroll_label, 1)
        midroll_row.addWidget(self.midroll_menu)

        form = QFormLayout(self)
        form.addRow("Баннер внизу:", banner_row)
        form.addRow("Высота баннера:", self.banner_share)
        form.addRow("Вставка в середину:", midroll_row)
        form.addRow("Показ картинки-рекламы:", self.midroll_seconds)
        form.addRow("Ширина вставки:", self.midroll_share)
        hint = QLabel("Баннер и вставка ставятся на все ролики. Субтитры поднимаются над баннером. "
                      "Во время вставки главное видео стоит на последнем кадре, реклама показывается поверх него.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        form.addRow(hint)

        self.banner_share.valueChanged.connect(lambda *_: self._save())
        self.midroll_seconds.valueChanged.connect(lambda *_: self._save())
        self.midroll_share.valueChanged.connect(lambda *_: self._save())
        self._refresh()

    # Значения ----------------------------------------------------------------

    def settings(self) -> AdSettings:
        """Текущие настройки. Ошибки файлов и диапазонов выявляются при validate()."""
        return AdSettings(
            banner=self._banner,
            banner_share=self.banner_share.value() / 100,
            midroll=self._midroll,
            midroll_seconds=float(self.midroll_seconds.value()),
            midroll_share=self.midroll_share.value() / 100,
        )

    # Выбор файлов -------------------------------------------------------------

    def _pick_banner(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Баннер", "", PICK_FILTER)
        if path:
            self._banner = path
            self._refresh()
            self._save()

    def _pick_midroll(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Вставка в середину", "", PICK_FILTER)
        if path:
            self._midroll = path
            self._refresh()
            self._save()

    def _clear_banner(self) -> None:
        self._banner = ""
        self._refresh()
        self._save()

    def _clear_midroll(self) -> None:
        self._midroll = ""
        self._refresh()
        self._save()

    def _refresh(self) -> None:
        self.banner_label.setText(_short(self._banner))
        self.banner_label.setToolTip(self._banner)
        self.midroll_label.setText(_short(self._midroll))
        self.midroll_label.setToolTip(self._midroll)

    # Память -------------------------------------------------------------------

    def _load(self) -> dict:
        try:
            value = self.ctx.db.get_setting(SETTINGS_KEY, {})
        except Exception:  # noqa: BLE001 — настройки не должны мешать открыть страницу
            return {}
        return value if isinstance(value, dict) else {}

    def _save(self) -> None:
        data = {
            "banner": self._banner,
            "banner_share": self.banner_share.value() / 100,
            "midroll": self._midroll,
            "midroll_seconds": float(self.midroll_seconds.value()),
            "midroll_share": self.midroll_share.value() / 100,
        }
        try:
            self.ctx.db.set_setting(SETTINGS_KEY, data)
        except Exception:  # noqa: BLE001 — выбор останется до закрытия программы
            pass


def _short(path: str) -> str:
    if not path:
        return ""
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    return name if len(name) <= 48 else name[:45] + "…"
