"""Панель нагрузки: настройки ресурсов и живые показатели CPU, RAM и задач."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.ui.flow_box import FlowBox
from ai_video_editor.core.resources import ResourceSettings
from ai_video_editor.ui.context import AppContext

REFRESH_MS = 2000


class ResourcePanel(QGroupBox):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__("Нагрузка и ресурсы", parent)
        self.ctx = ctx

        self.mode = QComboBox()
        self.mode.addItem("Автоматически: снижать при перегрузке", "auto")
        self.mode.addItem("Вручную: значения не меняются", "manual")
        self.threads = QSpinBox()
        self.threads.setRange(0, 64)
        self.threads.setSpecialValueText("авто (ядра − 1)")
        self.parallel = QSpinBox()
        self.parallel.setRange(1, 8)
        self.cpu_threshold = QSpinBox()
        self.cpu_threshold.setRange(30, 100)
        self.cpu_threshold.setSuffix(" %")
        self.memory_threshold = QSpinBox()
        self.memory_threshold.setRange(30, 100)
        self.memory_threshold.setSuffix(" %")
        self.mode.currentIndexChanged.connect(lambda *_: self._sync_enabled())

        self.live = QLabel("")
        self.live.setWordWrap(True)
        self.live.setObjectName("hint")
        self.apply_btn = QPushButton("Сохранить настройки нагрузки")
        self.apply_btn.setObjectName("primary")
        self.apply_btn.clicked.connect(self.save)
        self.reset_btn = QPushButton("Вернуть значения по умолчанию")
        self.reset_btn.clicked.connect(self.reset)
        self.status = QLabel("")
        self.status.setObjectName("hint")

        form = QFormLayout()
        form.addRow("Режим:", self.mode)
        form.addRow("Потоки CPU:", self.threads)
        form.addRow("Параллельных задач:", self.parallel)
        form.addRow("Порог CPU:", self.cpu_threshold)
        form.addRow("Порог RAM:", self.memory_threshold)

        hint = QLabel(
            "Аппаратное ускорение (VideoToolbox на Mac, NVENC на Windows) этими настройками не отключается. "
            "Потоки ограничивают программное кодирование и декодирование. Порог по 2 замерам подряд "
            "снижает нагрузку до половины потоков и одной задачи; возврат происходит при падении на 15 пунктов ниже порога."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        buttons = FlowBox()
        buttons.addWidget(self.apply_btn)
        buttons.addWidget(self.reset_btn)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.live)
        layout.addWidget(hint)
        layout.addWidget(buttons)
        layout.addWidget(self.status)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_live)
        self.timer.start(REFRESH_MS)

        self._load(ctx.governor.settings)
        self.refresh_live()

    def _load(self, s: ResourceSettings) -> None:
        self.mode.setCurrentIndex(self.mode.findData(s.mode))
        self.threads.setValue(s.max_threads)
        self.parallel.setValue(s.max_parallel)
        self.cpu_threshold.setValue(s.cpu_threshold)
        self.memory_threshold.setValue(s.memory_threshold)
        self._sync_enabled()

    def _sync_enabled(self) -> None:
        auto = self.mode.currentData() == "auto"
        self.cpu_threshold.setEnabled(auto)
        self.memory_threshold.setEnabled(auto)

    def _current(self) -> ResourceSettings:
        return ResourceSettings(
            mode=self.mode.currentData(),
            max_threads=self.threads.value(),
            max_parallel=self.parallel.value(),
            cpu_threshold=self.cpu_threshold.value(),
            memory_threshold=self.memory_threshold.value(),
        )

    def save(self) -> None:
        settings = self._current()
        self.ctx.db.set_setting("resources", settings.to_dict())
        self.ctx.governor.configure(settings)
        self.status.setText("Сохранено. Новые задачи получат новые ограничения; идущие не меняются.")
        self.refresh_live()

    def reset(self) -> None:
        self._load(ResourceSettings())
        self.save()

    def refresh_live(self) -> None:
        snap = self.ctx.governor.sample()
        self.live.setText(f"Сейчас: {snap.describe()}")

    def shutdown(self) -> None:
        self.timer.stop()
