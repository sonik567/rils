"""Интерфейс на русском: в пользовательских строках нет английских слов вне короткого списка терминов.

Проверка статическая (по исходникам UI), поэтому работает без PySide6.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "src" / "ai_video_editor" / "ui"

# Бренды, форматы и технические сокращения, которые остаются как есть.
ALLOWED = {
    "AI", "ffmpeg", "ffprobe", "YouTube", "TikTok", "Twitch", "Shorts", "HLS", "m3u8", "H.264", "H.265",
    "MP4", "PNG", "JPG", "GIF", "URL", "https", "OAuth", "Live", "Split", "Screen", "Rils", "Ctrl", "Cmd", "Mac",
    "Windows", "macOS", "Rosetta", "Terminal", "Info", "Get", "M1", "RTX", "NVENC", "VideoToolbox",
    "CPU", "RAM", "SRT", "ASS", "Pillow", "MM", "SS", "HH", "dd", "yyyy", "HH", "mm", "Fable", "API",
    "Testing", "Desktop", "Path", "ffmpeg", "ffprobe", "Unicode", "ID", "DB", "WAV", "PCM", "CSV", "JSON", "TXT", "PDF",
}
# Строки, которые не показываются пользователю: имена, форматы, ключи словарей.
STRING = re.compile(r'"([^"\n]*[A-Za-z][^"\n]*)"')
UI_CALL = re.compile(
    r'(QPushButton|QLabel|QCheckBox|QGroupBox|QMessageBox\.\w+|setText|setWindowTitle|addItem|addTab|'
    r'setToolTip|setPlaceholderText|setTitle|addRow|addWidget)\(')
SKIP_LINE = re.compile(r'setObjectName|objectName|UserRole|import |from |Qt\.|QSizePolicy|QFont|Signal\(')


def _latin_words(text: str) -> set[str]:
    # Выбрасываем подстановки {…} и escape-последовательности, чтобы не ловить код внутри f-строк.
    text = re.sub(r"\{[^}]*\}", " ", text)
    text = re.sub(r"\\[nt]", " ", text)
    words = (w.rstrip(".-") for w in re.findall(r"[A-Za-z][A-Za-z0-9.+-]*", text))
    return {w for w in words if len(w) > 2}


class RussianUiTests(unittest.TestCase):
    def test_no_english_words_in_user_visible_ui_strings(self):
        problems = []
        for path in sorted(ROOT.glob("*.py")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if not UI_CALL.search(line) or SKIP_LINE.search(line):
                    continue
                for literal in STRING.findall(line):
                    # Одно слово без пробелов — обычно ключ, идентификатор или код (auto, h264, name),
                    # такие строки не проверяем. Проверяем фразы, которые видит пользователь.
                    if " " not in literal.strip() or " if " in f" {literal} " or " else " in literal:
                        continue  # кусок условного выражения внутри f-строки, не текст
                    words = _latin_words(literal) - ALLOWED
                    if words:
                        problems.append(f"{path.name}:{number}: {sorted(words)} в «{literal[:60]}»")
        self.assertEqual(problems, [], "\n".join(problems))

    def test_window_and_nav_titles_are_russian(self):
        text = (ROOT / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("Rils — редактор видео", text)
        self.assertNotIn('"AI Video Editor"', text)


if __name__ == "__main__":
    unittest.main()
