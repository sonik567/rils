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
        for expected in ("Главная", "Создание видео", "Настройки"):
            self.assertTrue(any(label.startswith(expected) for label in labels), expected)

    def test_unfinished_sections_are_not_clickable(self):
        window = self._window()
        for i in range(window.nav.count()):
            item = window.nav.item(i)
            if "этап" in item.text():
                self.assertFalse(item.flags() & Qt.ItemFlag.ItemIsEnabled, item.text())

    def test_open_project_switches_page(self):
        pid = self.db.create_project("Смоук", str(Path(self._tmp.name)))
        window = self._window()
        window.open_project(pid)
        self.assertEqual(window.project.project_id, pid)
        # Страницы лежат внутри QScrollArea, поэтому сравниваем с областью прокрутки страницы.
        self.assertIs(window.stack.currentWidget(), window._scroll_for["project"])
        self.assertIs(window._scroll_for["project"].widget(), window.project)
        self.assertEqual(window.project.title_label.text(), "Смоук")


if __name__ == "__main__":
    unittest.main()
