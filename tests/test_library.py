import sqlite3
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.media import MediaInfo
from ai_video_editor.storage import db as dbmod
from ai_video_editor.storage.db import Database


def _info(name: str, kind: str = "video", duration: float = 10.0, has_audio: bool = True) -> MediaInfo:
    return MediaInfo(path=f"/media/{name}", kind=kind, duration=duration, width=1920, height=1080, fps=30,
                     has_audio=has_audio, codec="h264")


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "lib.sqlite3"
        self.db = Database(self.path)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_add_and_list_items(self):
        a = self.db.add_library_item(_info("a.mp4"), "source", size_bytes=100)
        b = self.db.add_library_item(_info("b.mp4"), "clip", size_bytes=50)
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        items = self.db.list_library()
        self.assertEqual({i.name for i in items}, {"a.mp4", "b.mp4"})
        clips = self.db.list_library(category="clip")
        self.assertEqual([i.name for i in clips], ["b.mp4"])
        self.assertTrue(clips[0].has_audio)
        self.assertEqual(clips[0].size_bytes, 50)

    def test_duplicate_path_is_ignored(self):
        self.assertIsNotNone(self.db.add_library_item(_info("a.mp4"), "source"))
        self.assertIsNone(self.db.add_library_item(_info("a.mp4"), "clip"))
        self.assertEqual(len(self.db.list_library()), 1)
        self.assertEqual(self.db.list_library()[0].category, "source")

    def test_unknown_category_is_rejected(self):
        with self.assertRaises(ValueError):
            self.db.add_library_item(_info("a.mp4"), "video")

    def test_search_is_literal_and_case_insensitive(self):
        self.db.add_library_item(_info("Interview_final.mp4"), "source")
        self.db.add_library_item(_info("interview50.mp4"), "source")
        self.db.add_library_item(_info("music.mp3", kind="audio"), "audio")
        found = [i.name for i in self.db.list_library(search="interview_")]
        self.assertEqual(found, ["Interview_final.mp4"])
        self.assertEqual(len(self.db.list_library(search="INTERVIEW")), 2)
        self.assertEqual(self.db.list_library(search="%"), [])

    def test_sort_orders(self):
        self.db.add_library_item(_info("b.mp4", duration=5), "source", size_bytes=10)
        self.db.add_library_item(_info("a.mp4", duration=50), "source", size_bytes=30)
        self.assertEqual([i.name for i in self.db.list_library(sort="name")], ["a.mp4", "b.mp4"])
        self.assertEqual([i.name for i in self.db.list_library(sort="duration")], ["a.mp4", "b.mp4"])
        self.assertEqual([i.name for i in self.db.list_library(sort="size")], ["a.mp4", "b.mp4"])
        self.assertEqual([i.name for i in self.db.list_library(sort="added")], ["a.mp4", "b.mp4"])

    def test_folders_filter_and_delete_keeps_items(self):
        folder = self.db.create_library_folder("Интервью")
        item = self.db.add_library_item(_info("a.mp4"), "source", folder_id=folder)
        self.db.add_library_item(_info("b.mp4"), "source")
        self.assertEqual([i.name for i in self.db.list_library(folder_id=folder)], ["a.mp4"])
        self.assertEqual([i.name for i in self.db.list_library(folder_id=0)], ["b.mp4"])

        self.db.rename_library_folder(folder, "Подкасты")
        self.assertEqual(self.db.list_library_folders()[0].name, "Подкасты")

        self.db.delete_library_folder(folder)
        self.assertEqual(self.db.list_library_folders(), [])
        moved = self.db.get_library_item(item)
        self.assertIsNone(moved.folder_id)
        self.assertEqual(len(self.db.list_library()), 2)

    def test_move_rename_and_remove_do_not_touch_files(self):
        real = Path(self._tmp.name) / "real.mp4"
        real.write_bytes(b"data")
        item = self.db.add_library_item(_info(real.name), "source")
        folder = self.db.create_library_folder("Папка")
        self.db.move_library_item(item, folder)
        self.db.rename_library_item(item, "Новое имя")
        found = self.db.get_library_item(item)
        self.assertEqual(found.folder_id, folder)
        self.assertEqual(found.name, "Новое имя")
        self.assertEqual(found.path, f"/media/{real.name}")

        self.db.remove_library_item(item)
        self.assertIsNone(self.db.get_library_item(item))
        self.assertTrue(real.exists())

    def test_library_survives_reopen(self):
        self.db.add_library_item(_info("a.mp4"), "source")
        self.db.close()
        self.db = Database(self.path)
        self.assertEqual(len(self.db.list_library()), 1)


class MigrationTests(unittest.TestCase):
    def test_version_one_database_gets_library_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript(dbmod._SCHEMA + "PRAGMA user_version = 1;")
            conn.close()

            db = Database(path)
            self.assertEqual(db.conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
            self.assertEqual(db.list_library(), [])
            db.create_library_folder("Тест")
            db.close()

    def test_newer_database_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "future.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript("PRAGMA user_version = 99;")
            conn.close()
            with self.assertRaises(RuntimeError):
                Database(path)


if __name__ == "__main__":
    unittest.main()
