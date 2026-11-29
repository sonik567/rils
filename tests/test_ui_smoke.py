"""Смоук-тест интерфейса с настоящим PySide6. Пропускается, если PySide6 не установлен.

Запускается в CI на offscreen-платформе. Проверяет, что окно создаётся, навигация
и переход к проекту работают.
"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    HAVE_QT = True
except ImportError:  # PySide6 не установлен
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 не установлен")
class MainWindowSmokeTests(unittest.TestCase):
    def setUp(self):
        from ai_video_editor.app_platform.binaries import find_tool
        from ai_video_editor.core.encoders import load_or_detect
        from ai_video_editor.storage.db import Database
        from ai_video_editor.ui.context import AppContext

        self.app = QApplication.instance() or QApplication([])
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        ffmpeg = find_tool("ffmpeg")
        ffprobe = find_tool("ffprobe")
        self.db = Database(tmp / "smoke.sqlite3")
        self.ctx = AppContext(
            db=self.db,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            thumbs_dir=tmp,
            encoder_cache=tmp / "encoders.json",
        )
        if ffmpeg:
            self.ctx.encoder_checks = load_or_detect(ffmpeg, None)
        else:
            self.ctx.encoder_checks = []

    def tearDown(self):
        for window in getattr(self, "_windows", []):
            worker = window._encoder_worker
            if worker is not None:
                worker.wait(15000)  # не даём завершиться тесту, пока поток работает
            window.close()
        self.db.close()
        self._tmp.cleanup()

    def _window(self):
        from ai_video_editor.ui.main_window import MainWindow

        window = MainWindow(self.ctx)
        self._windows = getattr(self, "_windows", []) + [window]
        return window

    def test_navigation_contains_all_sections(self):
        window = self._window()
        labels = [window.nav.item(i).text() for i in range(window.nav.count())]
        for expected in ("AI Монтаж", "Редактор", "Прямой эфир", "Настройки"):
            self.assertTrue(any(label.startswith(expected) for label in labels), expected)
        # Отдельных «Главной» и «Создания видео» больше нет: проекты и материалы живут в AI Монтаже.
        for removed in ("Главная", "Создание видео"):
            self.assertFalse(any(label.startswith(removed) for label in labels), removed)

    def test_app_opens_on_ai_montage_with_project(self):
        window = self._window()
        self.assertIs(window.stack.currentWidget(), window._scroll_for["analysis"])
        self.assertIsNotNone(window.analysis.project_id)
        self.assertEqual(window.analysis.project_combo.currentData(), window.analysis.project_id)

    def test_unfinished_sections_are_not_clickable(self):
        window = self._window()
        for i in range(window.nav.count()):
            item = window.nav.item(i)
            if "этап" in item.text():
                self.assertFalse(item.flags() & Qt.ItemFlag.ItemIsEnabled, item.text())

    def test_selecting_project_in_ai_montage_loads_it(self):
        pid = self.db.create_project("Смоук", str(Path(self._tmp.name)))
        window = self._window()
        window.analysis._fill_projects(select=pid)
        self.assertEqual(window.analysis.project_id, pid)
        self.assertEqual(window.analysis.project_page.project_id, pid)
        # Таймлайн и экспорт на странице скрыты: остаются только материалы проекта.
        self.assertTrue(window.analysis.project_page.compact)
        self.assertFalse(window.analysis.project_page.title_label.isVisible())


if __name__ == "__main__":
    unittest.main()
