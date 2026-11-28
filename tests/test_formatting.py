import unittest

from ai_video_editor.core.formatting import format_duration, format_size


class FormattingTests(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(format_duration(0), "00:00.0")
        self.assertEqual(format_duration(80.5), "01:20.5")
        self.assertEqual(format_duration(3725), "1:02:05.0")
        self.assertEqual(format_duration(-3), "00:00.0")

    def test_size(self):
        self.assertEqual(format_size(512), "512 Б")
        self.assertEqual(format_size(2048), "2.0 КБ")
        self.assertEqual(format_size(12 * 1024 * 1024), "12 МБ")
        self.assertEqual(format_size(3 * 1024**3), "3.0 ГБ")


if __name__ == "__main__":
    unittest.main()
