"""Статическая проверка: нет обращений к неопределённым именам в src/ai_video_editor.

Проверка делается через модуль symtable, который только разбирает код и не
импортирует его. Поэтому тест работает без PySide6 и без ffmpeg. Так ловятся
ошибки вида NameError, которые в Qt-коде проявляются только при открытии вкладки.

Отдельно зафиксированы две найденные ошибки: `ctx` в ui/analysis_page.py и
`free_pos` в engine/subtitles.py (функция _pos_tag).
"""
import builtins
import os
import symtable
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("VIRALCUT_DATA", str(Path(tempfile.mkdtemp(prefix="aive-static-")) / "data"))

from ai_video_editor.engine import subtitles as engine_subs  # noqa: E402

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "ai_video_editor"


def undefined_names(source: str, filename: str):
    """Возвращает список (строка, функция, имя) для глобальных имён, которых нет в модуле."""
    top = symtable.symtable(source, filename, "exec")
    module_defined = {
        s.get_name() for s in top.get_symbols()
        if s.is_assigned() or s.is_imported() or s.is_namespace()
    }
    found = []

    def walk(table):
        if table.get_type() != "module":
            for sym in table.get_symbols():
                name = sym.get_name()
                if (sym.is_referenced() and sym.is_global() and not sym.is_assigned()
                        and name not in module_defined and not hasattr(builtins, name)):
                    found.append((table.get_lineno(), table.get_name(), name))
        for child in table.get_children():
            walk(child)

    walk(top)
    return sorted(set(found))


class UndefinedNamesTests(unittest.TestCase):
    def test_package_has_no_undefined_global_names(self):
        problems = []
        for path in sorted(PACKAGE.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            for line, func, name in undefined_names(source, str(path)):
                problems.append(f"{path.relative_to(PACKAGE.parent.parent)}:{line} в {func}: {name}")
        self.assertEqual(problems, [], "Найдены неопределённые имена:\n" + "\n".join(problems))

    def test_scanner_detects_undefined_name(self):
        # Контроль самой проверки: она должна ловить заведомо плохой код.
        bad = "class A:\n    def f(self):\n        return missing_name\n"
        found = undefined_names(bad, "<bad>")
        self.assertIn("missing_name", [name for _l, _f, name in found])

    def test_scanner_ignores_defined_names(self):
        good = "import os\nX = 1\ndef f(a):\n    return os.sep, X, a, len\n"
        self.assertEqual(undefined_names(good, "<good>"), [])


class AnalysisPageCtxTests(unittest.TestCase):
    def test_moments_tab_uses_self_ctx(self):
        path = PACKAGE / "ui" / "analysis_page.py"
        source = path.read_text(encoding="utf-8")
        self.assertEqual(undefined_names(source, str(path)), [])
        self.assertIn("AdTemplateStore(self.ctx.db)", source)


class PosTagTests(unittest.TestCase):
    """Позиционирование субтитров: положение по умолчанию не меняется, free_pos работает."""

    def test_default_positions_unchanged(self):
        self.assertEqual(engine_subs._pos_tag("bottom", 0), "\\an2\\pos(540,1580)")
        self.assertEqual(engine_subs._pos_tag("top", 0), "\\an8\\pos(540,260)")
        self.assertEqual(engine_subs._pos_tag("middle", 0), "\\an5\\pos(540,960)")

    def test_offset_still_applies(self):
        self.assertEqual(engine_subs._pos_tag("top", 100), "\\an8\\pos(540,160)")
        self.assertEqual(engine_subs._pos_tag("bottom", 100), "\\an2\\pos(540,1480)")

    def test_free_pos_overrides_middle(self):
        self.assertEqual(engine_subs._pos_tag("middle", 0, [0.25, 0.5]),
                         "\\an5\\pos(270,960)")

    def test_free_pos_ignored_when_invalid(self):
        self.assertEqual(engine_subs._pos_tag("middle", 0, [0.5]), "\\an5\\pos(540,960)")
        self.assertEqual(engine_subs._pos_tag("middle", 0, None), "\\an5\\pos(540,960)")

    def test_free_pos_does_not_change_top_or_bottom(self):
        self.assertEqual(engine_subs._pos_tag("top", 0, [0.1, 0.1]), "\\an8\\pos(540,260)")
        self.assertEqual(engine_subs._pos_tag("bottom", 0, [0.1, 0.1]), "\\an2\\pos(540,1580)")


class BuildAssPositionTests(unittest.TestCase):
    WORDS = [
        {"word": "привет", "start": 0.5, "end": 1.0},
        {"word": "мир", "start": 1.0, "end": 1.5},
    ]

    def _dialogue(self, **kwargs):
        ass = engine_subs.build_ass(self.WORDS, 0.0, 3.0, **kwargs)
        return "\n".join(line for line in ass.splitlines() if line.startswith("Dialogue"))

    def test_build_ass_default_bottom_has_bottom_tag(self):
        self.assertIn("\\an2\\pos(540,1580)", self._dialogue())

    def test_build_ass_middle_with_free_pos_uses_it(self):
        text = self._dialogue(position="middle", free_pos=[0.25, 0.5])
        self.assertIn("\\an5\\pos(270,960)", text)

    def test_build_ass_middle_without_free_pos_uses_centre(self):
        text = self._dialogue(position="middle")
        self.assertIn("\\an5\\pos(540,960)", text)


if __name__ == "__main__":
    unittest.main()
