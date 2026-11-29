"""Диагностика ширины: что задаёт минимальную ширину каждого раздела.

Запуск (из папки проекта, в том же окружении, где работает приложение):
    python3 scripts/layout_diag.py            # с окном на экране
    python3 scripts/layout_diag.py --offscreen

Для каждого раздела печатает:
- минимальную ширину содержимого (если она больше окна, будет горизонтальная прокрутка);
- самые «широкие» видимые виджеты: их минимальная ширина, класс, текст или имя.
Скрипт ничего не меняет и использует временную базу данных.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
WINDOW_WIDTH = 1000
TOP = 6


def describe(widget) -> str:
    name = widget.objectName() or ""
    text = ""
    if hasattr(widget, "text"):
        try:
            text = str(widget.text())
        except TypeError:
            text = ""
    if hasattr(widget, "placeholderText") and not text:
        text = widget.placeholderText()
    text = (text[:40] + "…") if len(text) > 40 else text
    return f"{type(widget).__name__}" + (f" «{name}»" if name else "") + (f" «{text}»" if text else "")


def main() -> int:
    if "--offscreen" in sys.argv:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    try:
        from PySide6.QtWidgets import QApplication, QWidget
    except ImportError:
        print("PySide6 не установлен.")
        return 1

    from ai_video_editor.storage.db import Database
    from ai_video_editor.ui.app import STYLE
    from ai_video_editor.ui.context import AppContext
    from ai_video_editor.ui.main_window import NAV_ITEMS, MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    temp = tempfile.TemporaryDirectory(prefix="rils-layout-diag-")
    try:
        db = Database(Path(temp.name) / "diag.sqlite3")
        ctx = AppContext(db=db, ffmpeg=None, ffprobe=None, thumbs_dir=Path(temp.name) / "thumbs",
                         encoder_cache=Path(temp.name) / "encoders.json")
        ctx.thumbs_dir.mkdir(parents=True, exist_ok=True)
        window = MainWindow(ctx)
        window.resize(WINDOW_WIDTH, 640)
        window.show()
        app.processEvents()

        print(f"Диагностика ширины при окне {WINDOW_WIDTH} px")
        for index, (title, key, _stage) in enumerate(NAV_ITEMS):
            if key is None:
                continue
            window.nav.setCurrentRow(index)
            app.processEvents()
            page = window._pages[key]
            content_min = page.minimumSizeHint().width()
            print(f"\n== {title}: минимум содержимого {content_min} px")
            rows = []
            for widget in page.findChildren(QWidget):
                if widget.isHidden() or not widget.isVisibleTo(page):
                    continue
                width = widget.minimumSizeHint().width()
                if width > 200:
                    rows.append((width, describe(widget)))
            for width, label in sorted(rows, reverse=True)[:TOP]:
                print(f"   {width:5d} px  {label}")
        window.close()
    finally:
        temp.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
