import sqlite3
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings, export
from ai_video_editor.core.media import probe
from ai_video_editor.core.timeline import MIN_SEGMENT, Timeline, TimelineError, TimelineItem
from ai_video_editor.storage import db as dbmod
from ai_video_editor.storage.db import Database
from tests.support import FFMPEG, FFPROBE, FixtureCase, requires_ffmpeg


def _item(name: str = "a.mp4", start: float = 0.0, end: float = 10.0, duration: float = 60.0) -> TimelineItem:
    return TimelineItem(path=f"/media/{name}", kind="video", start=start, end=end, has_audio=True,
                        name=name, source_duration=duration)


class TimelineModelTests(unittest.TestCase):
    def test_duration_and_starts(self):
        t = Timeline()
        t.add(_item("a", 0, 5))
        t.add(_item("b", 10, 13))
        self.assertAlmostEqual(t.duration, 8.0)
        self.assertEqual(t.starts(), [0.0, 5.0])

    def test_locate_maps_global_time_to_item(self):
        t = Timeline([_item("a", 0, 5), _item("b", 10, 13)])
        self.assertEqual(t.locate(0), (0, 0.0))
        self.assertEqual(t.locate(4.5), (0, 4.5))
        self.assertEqual(t.locate(5.5), (1, 0.5))
        # За концом монтажа возвращается последний фрагмент с полным смещением
        self.assertEqual(t.locate(100), (1, 3.0))
        self.assertIsNone(Timeline().locate(1))

    def test_split_creates_two_adjacent_parts(self):
        t = Timeline([_item("a", 0, 10)])
        left, right = t.split_at(4.0)
        self.assertEqual((left, right), (0, 1))
        self.assertEqual((t.items[0].start, t.items[0].end), (0.0, 4.0))
        self.assertEqual((t.items[1].start, t.items[1].end), (4.0, 10.0))
        self.assertAlmostEqual(t.duration, 10.0)

    def test_split_near_edge_is_refused(self):
        t = Timeline([_item("a", 0, 10)])
        with self.assertRaises(TimelineError):
            t.split_at(MIN_SEGMENT / 2)
        with self.assertRaises(TimelineError):
            t.split_at(10 - MIN_SEGMENT / 2)
        self.assertEqual(len(t.items), 1)

    def test_split_in_second_item_uses_its_source_offset(self):
        t = Timeline([_item("a", 0, 5), _item("b", 20, 30)])
        t.split_at(7.0)  # 2 с во втором фрагменте, это 22 с исходника
        self.assertEqual((t.items[1].start, t.items[1].end), (20.0, 22.0))
        self.assertEqual((t.items[2].start, t.items[2].end), (22.0, 30.0))

    def test_delete_and_move(self):
        t = Timeline([_item("a"), _item("b"), _item("c")])
        t.move(0, 1)
        self.assertEqual([i.name for i in t.items], ["b", "a", "c"])
        t.move(0, -1)  # выход за край игнорируется
        self.assertEqual([i.name for i in t.items], ["b", "a", "c"])
        t.delete(1)
        self.assertEqual([i.name for i in t.items], ["b", "c"])
        with self.assertRaises(TimelineError):
            t.delete(5)

    def test_trim_is_validated(self):
        t = Timeline([_item("a", 0, 10)])
        t.set_start(0, 2)
        t.set_end(0, 8)
        self.assertEqual((t.items[0].start, t.items[0].end), (2, 8))
        with self.assertRaises(TimelineError):
            t.set_end(0, 2.05)  # короче минимума
        with self.assertRaises(TimelineError):
            t.set_start(0, 7.95)
        with self.assertRaises(TimelineError):
            t.set_end(0, 61)  # за пределами исходника (60 с)
        with self.assertRaises(TimelineError):
            t.set_start(0, -1)
        self.assertEqual((t.items[0].start, t.items[0].end), (2, 8))

    def test_segments_match_timeline(self):
        t = Timeline([_item("a", 1, 4), _item("b", 0, 2)])
        segs = t.to_segments()
        self.assertEqual([(s.path, s.start, s.end) for s in segs], [("/media/a", 1, 4), ("/media/b", 0, 2)])
        self.assertTrue(all(s.has_audio for s in segs))

    def test_json_roundtrip(self):
        t = Timeline([_item("a", 1, 4), _item("b", 0, 2)])
        restored = Timeline.from_json(t.to_json())
        self.assertEqual(restored, t)
        self.assertEqual(Timeline.from_json(""), Timeline())


class TimelineStorageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "e.sqlite3"
        self.db = Database(self.path)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_save_update_list_delete(self):
        tid = self.db.save_timeline("Черновик", Timeline([_item()]).to_json())
        self.assertEqual(self.db.list_timelines()[0][1], "Черновик")
        self.db.save_timeline("Версия 2", Timeline().to_json(), timeline_id=tid)
        name, data = self.db.get_timeline(tid)
        self.assertEqual(name, "Версия 2")
        self.assertEqual(Timeline.from_json(data), Timeline())
        self.assertEqual(len(self.db.list_timelines()), 1)
        self.db.delete_timeline(tid)
        self.assertIsNone(self.db.get_timeline(tid))

    def test_timelines_survive_reopen(self):
        tid = self.db.save_timeline("Сохранённый", Timeline([_item()]).to_json())
        self.db.close()
        self.db = Database(self.path)
        name, _data = self.db.get_timeline(tid)
        self.assertEqual(name, "Сохранённый")

    def test_version_two_database_gets_editor_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v2.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript(dbmod._SCHEMA + dbmod._LIBRARY_SCHEMA + "PRAGMA user_version = 2;")
            conn.close()
            db = Database(path)
            self.assertEqual(db.conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
            self.assertEqual(db.list_timelines(), [])
            db.close()


SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


class TimelineExportTests(FixtureCase):
    @requires_ffmpeg
    def test_cut_reordered_timeline_exports_expected_length(self):
        src = self.fixtures.video_av  # 3 с
        timeline = Timeline()
        timeline.add(TimelineItem(str(src), "video", 0.0, 3.0, True, "av", 3.0))
        timeline.split_at(1.0)  # 1 с + 2 с
        timeline.set_end(1, 2.5)  # второй кусок 1.5 с
        timeline.move(1, -1)  # 1.5 с выносится вперёд, всего 2.5 с
        out = Path(self._tmp) / "edited.mp4"
        settings = ExportSettings(short_side=720, fps=30, codec="h264")
        export(timeline.to_segments(), settings, SOFTWARE_H264, out, FFMPEG)
        info = probe(out, FFPROBE)
        self.assertAlmostEqual(info.duration, timeline.duration, delta=0.2)


if __name__ == "__main__":
    unittest.main()
