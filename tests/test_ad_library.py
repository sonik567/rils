"""Библиотека рекламных шаблонов: добавление, сохранение после перезапуска, переименование, копия, удаление."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.ad_library import AdLibrary, AdLibraryError
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg


@requires_ffmpeg
class AdLibraryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.png = self.root / "promo.png"
        self.mp4 = self.root / "promo.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=120x80",
                        "-frames:v", "1", str(self.png)], check=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=25:d=3",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(self.mp4)], check=True)

    def tearDown(self):
        self._tmp.cleanup()

    def library(self):
        return AdLibrary(self.root / "library")

    def test_add_image_and_video_then_survive_restart(self):
        lib = self.library()
        image = lib.add(self.png, FFPROBE, name="Баннер")
        video = lib.add(self.mp4, FFPROBE)
        self.assertEqual(image.kind, "image")
        self.assertEqual(video.kind, "video")
        self.assertAlmostEqual(video.duration, 3.0, delta=0.2)
        self.assertTrue(Path(image.file).exists())
        # Новый объект на той же папке — как после перезапуска приложения.
        again = self.library()
        names = {t.name for t in again.list()}
        self.assertIn("Баннер", names)
        self.assertEqual(len(again.list()), 2)

    def test_rename_duplicate_delete(self):
        lib = self.library()
        item = lib.add(self.png, FFPROBE)
        lib.rename(item.id, "Новый")
        self.assertEqual(lib.get(item.id).name, "Новый")
        copy = lib.duplicate(item.id)
        self.assertNotEqual(copy.file, item.file)
        self.assertTrue(Path(copy.file).exists())
        lib.delete(item.id)
        self.assertIsNone(lib.path_of(item.id))
        self.assertFalse(Path(item.file).exists())
        self.assertIsNotNone(lib.get(copy.id))

    def test_bad_input_is_refused(self):
        lib = self.library()
        text = self.root / "note.txt"
        text.write_text("x", encoding="utf-8")
        with self.assertRaises(AdLibraryError):
            lib.add(text, FFPROBE)
        with self.assertRaises(AdLibraryError):
            lib.add(self.root / "missing.png", FFPROBE)
        with self.assertRaises(AdLibraryError):
            lib.rename("nope", "x")

    def test_broken_index_is_backed_up_not_lost(self):
        lib = self.library()
        lib.add(self.png, FFPROBE)
        lib.index_path.write_text("{ не json", encoding="utf-8")
        with self.assertRaises(AdLibraryError):
            lib.list()
        self.assertTrue(lib.index_path.with_suffix(".broken.json").exists())


if __name__ == "__main__":
    unittest.main()
