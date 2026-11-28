import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.media import MediaInfo
from ai_video_editor.storage.db import Database


def _info(name: str) -> MediaInfo:
    return MediaInfo(path=f"/media/{name}", kind="video", duration=10.0, width=1920, height=1080, fps=30, has_audio=True)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "test.sqlite3"
        self.db = Database(self.path)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_project_crud_and_settings(self):
        pid = self.db.create_project("Ролик", "/out")
        project = self.db.get_project(pid)
        self.assertEqual(project.name, "Ролик")
        self.assertEqual(project.export_settings, ExportSettings())

        self.db.set_export_settings(pid, ExportSettings(aspect="16:9", short_side=2160, fps=60, codec="h265"))
        self.db.rename_project(pid, "Новое имя")
        project = self.db.get_project(pid)
        self.assertEqual(project.name, "Новое имя")
        self.assertEqual(project.export_settings.codec, "h265")
        self.assertEqual(project.export_settings.short_side, 2160)

        self.db.delete_project(pid)
        self.assertIsNone(self.db.get_project(pid))

    def test_state_survives_reopen(self):
        pid = self.db.create_project("Сохранённый", "/out")
        mid = self.db.add_media(pid, _info("a.mp4"), None)
        self.db.add_clip(pid, mid, 1.0, 4.0)
        self.db.set_setting("encoder_override", "libx264")
        self.db.close()

        self.db = Database(self.path)
        self.assertEqual(self.db.get_project(pid).name, "Сохранённый")
        self.assertEqual([m.info.path for m in self.db.list_media(pid)], ["/media/a.mp4"])
        clip = self.db.list_clips(pid)[0]
        self.assertEqual((clip.in_point, clip.out_point), (1.0, 4.0))
        self.assertEqual(self.db.get_setting("encoder_override"), "libx264")

    def test_duplicate_media_ignored(self):
        pid = self.db.create_project("p", "/out")
        self.assertIsNotNone(self.db.add_media(pid, _info("a.mp4"), None))
        self.assertIsNone(self.db.add_media(pid, _info("a.mp4"), None))
        self.assertEqual(len(self.db.list_media(pid)), 1)

    def test_removing_media_removes_its_clips(self):
        pid = self.db.create_project("p", "/out")
        m1 = self.db.add_media(pid, _info("a.mp4"), None)
        m2 = self.db.add_media(pid, _info("b.mp4"), None)
        self.db.add_clip(pid, m1, 0, 2)
        self.db.add_clip(pid, m2, 0, 3)
        self.db.remove_media(m1)
        clips = self.db.list_clips(pid)
        self.assertEqual([c.media_id for c in clips], [m2])

    def test_deleting_project_removes_everything(self):
        pid = self.db.create_project("p", "/out")
        mid = self.db.add_media(pid, _info("a.mp4"), None)
        self.db.add_clip(pid, mid, 0, 1)
        self.db.delete_project(pid)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM media").fetchone()[0], 0)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM clips").fetchone()[0], 0)

    def test_clip_order_and_move(self):
        pid = self.db.create_project("p", "/out")
        mid = self.db.add_media(pid, _info("a.mp4"), None)
        first = self.db.add_clip(pid, mid, 0, 1)
        second = self.db.add_clip(pid, mid, 1, 2)
        self.db.move_clip(pid, second, -1)
        self.assertEqual([c.id for c in self.db.list_clips(pid)], [second, first])
        self.db.move_clip(pid, second, -1)  # уже первый: ничего не происходит
        self.assertEqual([c.id for c in self.db.list_clips(pid)], [second, first])

    def test_range_update(self):
        pid = self.db.create_project("p", "/out")
        mid = self.db.add_media(pid, _info("a.mp4"), None)
        cid = self.db.add_clip(pid, mid, 0, 5)
        self.db.update_clip_range(cid, 1.5, 3.0)
        clip = self.db.list_clips(pid)[0]
        self.assertEqual((clip.in_point, clip.out_point), (1.5, 3.0))


if __name__ == "__main__":
    unittest.main()
