"""Главное окно: навигация слева, страницы справа."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtCore import QSize, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ai_video_editor.core.encoders import load_or_detect
from ai_video_editor.ui.analysis_page import AnalysisPage
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.editor_page import EditorPage
from ai_video_editor.ui.theme import FAINT
from ai_video_editor.ui.library_page import LibraryPage
from ai_video_editor.ui.live_page import LivePage
from ai_video_editor.ui.ads_page import AdsPage
from ai_video_editor.ui.publish_page import PublishPage
from ai_video_editor.ui.settings_page import SettingsPage
from ai_video_editor.ui.ai_split_page import AiSplitPage
from ai_video_editor.ui.split_page import SplitPage
from ai_video_editor.ui.workers import TaskWorker

# (название, ключ страницы или None, этап, в котором появится)
# Разделы сгруппированы. Строка без ключа (None) — заголовок группы, на него нельзя нажать.
NAV_ITEMS: tuple[tuple[str, str | None, str], ...] = (
    ("МОНТАЖ", None, ""),
    ("AI Монтаж", "analysis", ""),
    ("Редактор", "editor", ""),
    ("AI-сплит-экран", "ai_split", ""),
    ("Сплит вручную", "split", ""),
    ("ЭФИР", None, ""),
    ("Прямой эфир", "live", ""),
    ("ПУБЛИКАЦИЯ", None, ""),
    ("Реклама", "ads", ""),
    ("Публикация", "publish", ""),
    ("ХРАНЕНИЕ", None, ""),
    ("Библиотека", "library", ""),
    ("Настройки", "settings", ""),
)


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self._encoder_worker: TaskWorker | None = None
        self.setWindowTitle("Rils — редактор видео")
        self.resize(1240, 780)
        self.setMinimumSize(1240, 640)

        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(216)
        self.stack = QStackedWidget()

        self.analysis = AnalysisPage(ctx)
        self.library = LibraryPage(ctx)
        self.editor = EditorPage(ctx)
        self.ai_split = AiSplitPage(ctx)
        self.split = SplitPage(ctx)
        self.live = LivePage(ctx)
        self.ads = AdsPage(ctx)
        self.publish = PublishPage(ctx)
        self.settings = SettingsPage(ctx, on_recheck=self.start_encoder_check)
        self._pages: dict[str, QWidget] = {
            "analysis": self.analysis,
            "library": self.library,
            "editor": self.editor,
            "ai_split": self.ai_split,
            "split": self.split,
            "live": self.live,
            "ads": self.ads,
            "publish": self.publish,
            "settings": self.settings,
        }
        # Каждая страница в прокрутке: если содержимое шире окна, появляется полоса прокрутки,
        # а окно не растягивается за пределы экрана.
        self._scroll_for: dict[str, QScrollArea] = {}
        for key, page in self._pages.items():
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setWidget(page)
            self._scroll_for[key] = area
            self.stack.addWidget(area)

        for title, key, stage in NAV_ITEMS:
            label = f"{title}  ({stage})" if stage else title
            item = QListWidgetItem(label)
            if key is None:
                # Заголовок группы: мелкие жирные буквы, отступ сверху; не выбирается.
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                heading_font = QFont()
                heading_font.setPointSizeF(9.0)
                heading_font.setBold(True)
                item.setFont(heading_font)
                item.setForeground(QColor(FAINT))
                item.setSizeHint(QSize(0, 34))
            else:
                item.setData(Qt.ItemDataRole.UserRole, key)
            self.nav.addItem(item)
        self.nav.currentItemChanged.connect(self._on_nav)

        self.analysis.clips_ready.connect(lambda paths: self.library.add_paths(paths, category="clip"))
        self.library.open_in_editor.connect(self.open_in_editor)

        # Верхняя панель: название продукта и текущий раздел, как в профессиональных редакторах.
        topbar = QFrame()
        topbar.setObjectName("topbar")
        top = QHBoxLayout(topbar)
        top.setContentsMargins(20, 10, 20, 10)
        badge = QLabel("Rils")
        badge.setObjectName("badge")
        self.crumb = QLabel("")
        self.crumb.setObjectName("crumb")
        top.addWidget(badge)
        top.addSpacing(10)
        top.addWidget(self.crumb)
        top.addStretch(1)
        local = QLabel("● Локально · без облака")
        local.setObjectName("local")
        top.addWidget(local)

        container = QWidget()
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(topbar)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.nav)
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)
        self.setCentralWidget(container)

        self.load_label = QLabel("")
        self.statusBar().addPermanentWidget(self.load_label)
        self.load_timer = QTimer(self)
        self.load_timer.timeout.connect(self._refresh_load)
        self.load_timer.start(2000)
        self._refresh_load()
        self.statusBar().showMessage("Проверка энкодеров…")
        self.start_encoder_check()
        self._tighten_layout()
        self._select("analysis")

    def _tighten_layout(self) -> None:
        """Уменьшаем минимальную ширину, которую задают длинные подписи и списки. Иначе страницы
        не сжимаются до ширины окна и появляется горизонтальная прокрутка."""
        for combo in self.findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
        for label in self.findChildren(QLabel):
            if not label.wordWrap() and not label.pixmap() and len(label.text()) > 32:
                label.setWordWrap(True)

    def _refresh_load(self) -> None:
        snap = self.ctx.governor.snapshot()
        self.load_label.setText(snap.describe())

    def _select(self, key: str) -> None:
        for i in range(self.nav.count()):
            if self.nav.item(i).data(Qt.ItemDataRole.UserRole) == key:
                self.nav.setCurrentRow(i)
                return

    def _on_nav(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if current is None:
            return
        key = current.data(Qt.ItemDataRole.UserRole)
        self.crumb.setText(current.text().split("  (")[0])
        if key in self._pages:
            self.stack.setCurrentWidget(self._scroll_for[key])
            ad_choice = getattr(self._pages[key], "ad", None)
            if ad_choice is not None and hasattr(ad_choice, "refresh"):
                ad_choice.refresh()  # шаблоны могли измениться на странице «Реклама»
            if key == "library":
                self.library.refresh()
            if key == "publish":
                self.publish.refresh_accounts()
                self.publish.refresh_lists()
                self.publish.refresh_queue()
            if key == "ads":
                self.ads.refresh()
            if key == "split":
                self.split.refresh_sources()
            if key == "editor":
                self.editor.refresh_timelines()
                self.editor.refresh_sources()

    def open_in_editor(self, item_id: int) -> None:
        self.editor.add_library_item(item_id)
        self._select("editor")

    def start_encoder_check(self, force: bool = False) -> None:
        if not self.ctx.ffmpeg:
            self.ctx.encoder_checks = []
            self.encoders_changed()
            return
        self.ctx.encoder_checks = None
        self.encoders_changed()
        ffmpeg = self.ctx.ffmpeg
        cache = self.ctx.encoder_cache

        worker = TaskWorker(lambda _report, _cancel: load_or_detect(ffmpeg, cache, force=force), self)
        worker.succeeded.connect(self._on_encoders_ready)
        worker.failed.connect(lambda msg: self.statusBar().showMessage(f"Проверка энкодеров не удалась: {msg}"))
        self._encoder_worker = worker
        worker.start()

    def _on_encoders_ready(self, checks: object) -> None:
        self.ctx.encoder_checks = list(checks)  # type: ignore[arg-type]
        self.encoders_changed()
        self.statusBar().showMessage("Энкодеры проверены")

    def encoders_changed(self) -> None:
        self.analysis.project_page.refresh_encoders()
        self.settings.refresh_encoders()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - имя из Qt
        """Останавливаем фоновые задачи до выхода. Иначе Qt падает с «QThread destroyed while running»."""
        if not self.publish.confirm_close():
            event.ignore()
            return
        self.analysis.shutdown()
        self.library.shutdown()
        self.load_timer.stop()
        self.settings.resources.shutdown()
        self.editor.shutdown()
        self.split.shutdown()
        self.ai_split.shutdown()
        self.live.shutdown()
        self.publish.shutdown()
        project = self.analysis.project_page
        for worker in (self._encoder_worker, project._import_worker, project._download_worker,
                       project._export_worker):
            if worker is not None:
                worker.request_cancel()
                worker.wait(15000)
        super().closeEvent(event)
