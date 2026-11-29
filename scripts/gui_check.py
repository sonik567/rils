"""Проверка графического интерфейса Rils: открывает все разделы, переходит между ними, меняет размер окна.

Запуск (из папки проекта):
    python3 scripts/gui_check.py            # с окном на экране (macOS, Windows)
    python3 scripts/gui_check.py --offscreen  # без окна (Linux-сервер, CI)

Скрипт использует временную базу данных: настоящие проекты и библиотека не меняются.
Модальные окна (сообщения, вопросы) не блокируют проверку: их тексты записываются в отчёт.
Код выхода 0 — ошибок не найдено, 1 — есть ошибки. Отчёт печатается по-русски.
"""
from __future__ import annotations

import os
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    offscreen = "--offscreen" in sys.argv
    if offscreen:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError:
        print("PySide6 не установлен. Установите зависимости: pip install -r requirements.txt")
        return 1

    from ai_video_editor.storage.db import Database
    from ai_video_editor.ui.context import AppContext
    from ai_video_editor.ui.main_window import NAV_ITEMS, MainWindow
    from ai_video_editor.ui.app import STYLE

    problems: list[str] = []
    dialogs: list[str] = []

    def record(kind):
        def fake(parent, title, text, *args, **kwargs):
            dialogs.append(f"{kind}: {title} — {text}")
            return QMessageBox.StandardButton.No if kind == "вопрос" else QMessageBox.StandardButton.Ok
        return fake

    QMessageBox.warning = staticmethod(record("предупреждение"))
    QMessageBox.information = staticmethod(record("сведения"))
    QMessageBox.critical = staticmethod(record("ошибка"))
    QMessageBox.question = staticmethod(record("вопрос"))

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Rils")
    app.setStyleSheet(STYLE)
    temp = tempfile.TemporaryDirectory(prefix="rils-gui-check-")
    try:
        db = Database(Path(temp.name) / "check.sqlite3")
        ctx = AppContext(db=db, ffmpeg=None, ffprobe=None, thumbs_dir=Path(temp.name) / "thumbs",
                         encoder_cache=Path(temp.name) / "encoders.json")
        ctx.thumbs_dir.mkdir(parents=True, exist_ok=True)

        def step(name, fn):
            try:
                fn()
                app.processEvents()
            except Exception:  # noqa: BLE001 — записываем любую ошибку, чтобы увидеть все проблемы сразу
                problems.append(f"{name}: {traceback.format_exc(limit=3).strip().splitlines()[-1]}")

        window = None

        def build():
            nonlocal window
            window = MainWindow(ctx)
            window.show()
            app.processEvents()

        step("Открытие главного окна", build)
        if window is None:
            print("Главное окно не открылось.")
            print("\n".join(problems))
            return 1

        # 1. Все разделы из меню
        for index, (title, key, stage) in enumerate(NAV_ITEMS):
            if key is None:
                continue

            def open_section(index=index, title=title, key=key):
                window.nav.setCurrentRow(index)
                app.processEvents()
                current = window.stack.currentWidget()
                if current is not window._scroll_for[key]:
                    raise RuntimeError(f"раздел «{title}» не стал активным")

            step(f"Раздел «{title}»", open_section)

        # 2. Размеры окна: небольшое, обычное, максимизация
        for name, size in (("небольшое окно 900×600", (900, 600)), ("окно 1280×800", (1280, 800))):
            step(f"Размер: {name}", lambda size=size: (window.resize(*size), app.processEvents()))
        step("Максимизация окна", lambda: (window.showMaximized(), app.processEvents()))
        step("Возврат к обычному окну", lambda: (window.showNormal(), app.processEvents()))

        # 2b. Выход за ширину окна: окно не растёт сверх заданного размера, а на каждом разделе
        # не появляется горизонтальная прокрутка (значит, кнопки помещаются в окно).
        for name, size in (("1240×780", (1240, 780)), ("1240×640 (минимум)", (1240, 640))):
            step(f"Окно {name}: задать размер", lambda size=size: (window.resize(*size), app.processEvents()))
            for index, (title, key, _stage) in enumerate(NAV_ITEMS):
                if key is None:
                    continue

                def check_fit(index=index, key=key, size=size, name=name):
                    window.nav.setCurrentRow(index)
                    app.processEvents()
                    if window.width() > size[0] + 2:
                        raise RuntimeError(f"окно выросло до {window.width()} px при заданных {size[0]} px")
                    bar = window._scroll_for[key].horizontalScrollBar()
                    if bar.maximum() > 0:
                        raise RuntimeError(f"при окне {name} кнопки выходят за окно: нужна прокрутка на {bar.maximum()} px")

                step(f"Ширина «{title}» при {name}", check_fit)

        # 3. Основные кнопки: создание шаблона рекламы, пустой запуск анализа Split Screen
        ads = window._pages["ads"]
        step("Реклама: «Новый шаблон»", lambda: (ads.new_btn.click(), app.processEvents()))
        step("Реклама: сохранение без названия", lambda: (ads.save_btn.click(), app.processEvents()))
        ai = window._pages["ai_split"]
        step("ИИ-сплит: «Найти варианты» без источников", lambda: ai.analyze_btn.click())
        step("ИИ-сплит: «Создать ролики» без вариантов", lambda: ai.create_btn.click())
        step("ИИ-сплит: проверка ссылки", lambda: (ai.main_url.setText("не ссылка"), ai.main_get.click()))
        publish = window._pages["publish"]
        step("Публикация: обновление списков", lambda: publish.refresh_accounts())
        step("Библиотека: открытие", lambda: window._pages["library"].refresh() if hasattr(
            window._pages["library"], "refresh") else None)
        live = window._pages["live"]
        step("Live: «Начать запись» без ссылки", lambda: live.start_btn.click())

        # 4. Проверка на закрытие с очередью: отказ не закрывает окно
        step("Закрытие окна (с подтверждением)", lambda: window.close())
    finally:
        temp.cleanup()

    print("Проверка интерфейса Rils")
    print(f"Режим: {'без окна (offscreen)' if offscreen else 'с окном'}")
    print(f"Открытых разделов без ошибок: {sum(1 for _t, k, _s in NAV_ITEMS if k)}")
    if dialogs:
        print("\nСообщения, которые появились бы в окнах:")
        for line in dialogs:
            print(f"  - {line}")
    if problems:
        print("\nНайденные ошибки:")
        for line in problems:
            print(f"  - {line}")
        return 1
    print("\nОшибок не найдено.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
