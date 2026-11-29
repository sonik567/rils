import tempfile
import unittest
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ai_video_editor.core.publish_queue import (
    PublishSettings,
    QueueError,
    can_cancel,
    can_retry,
    file_sha256,
    is_due,
    pick_next,
    plan_jobs,
    render_title,
    youtube_description,
)
from ai_video_editor.storage.db import Database

NOW = datetime(2026, 6, 1, 12, 0, 0)


@dataclass
class Acc:
    id: int
    platform: str


class TemplateTests(unittest.TestCase):
    def test_placeholders_are_filled(self):
        self.assertEqual(render_title("Ролик {n}: {name}", "clip", 3), "Ролик 3: clip")

    def test_empty_title_falls_back_to_file_name_and_is_capped(self):
        self.assertEqual(render_title("   ", "file", 1), "file")
        self.assertLessEqual(len(render_title("x" * 300, "f", 1)), 100)

    def test_youtube_gets_shorts_tag_once(self):
        self.assertEqual(youtube_description("Текст"), "Текст\n#Shorts")
        self.assertEqual(youtube_description("Текст\n#Shorts"), "Текст\n#Shorts")


class HashAndTimeTests(unittest.TestCase):
    def test_hash_is_content_based(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.mp4"
            b = Path(tmp) / "copy-of-a.mp4"
            c = Path(tmp) / "c.mp4"
            a.write_bytes(b"same content")
            b.write_bytes(b"same content")
            c.write_bytes(b"other")
            self.assertEqual(file_sha256(a), file_sha256(b))
            self.assertNotEqual(file_sha256(a), file_sha256(c))

    def test_due_time(self):
        self.assertTrue(is_due("", NOW))
        self.assertTrue(is_due("2026-06-01T11:59:00", NOW))
        self.assertFalse(is_due("2026-06-01T12:00:01", NOW))
        with self.assertRaises(QueueError):
            is_due("завтра", NOW)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.clip_a = self.root / "a.mp4"
        self.clip_b = self.root / "b.mp4"
        self.clip_a.write_bytes(b"AAA")
        self.clip_b.write_bytes(b"BBB")
        self.accounts = [Acc(1, "youtube"), Acc(2, "youtube"), Acc(3, "tiktok")]

    def tearDown(self):
        self._tmp.cleanup()

    def test_every_clip_goes_to_every_account(self):
        jobs, batch = plan_jobs([self.clip_a, self.clip_b], self.accounts, PublishSettings(), NOW,
                                find_duplicate=lambda a, h: None)
        self.assertEqual(len(jobs), 6)
        self.assertEqual({j.status for j in jobs}, {"queued"})
        self.assertEqual(len(batch), 12)
        youtube = [j for j in jobs if j.platform == "youtube"][0]
        self.assertTrue(youtube.description.endswith("#Shorts"))
        self.assertEqual(youtube.privacy, "private")
        tiktok = [j for j in jobs if j.platform == "tiktok"][0]
        self.assertEqual(tiktok.privacy, "SELF_ONLY")

    def test_duplicates_are_marked_not_dropped(self):
        jobs, _ = plan_jobs([self.clip_a], self.accounts, PublishSettings(), NOW,
                            find_duplicate=lambda a, h: {"id": 77} if a == 2 else None)
        marked = [j for j in jobs if j.duplicate_of]
        self.assertEqual([(j.account_id, j.duplicate_of) for j in marked], [(2, 77)])
        self.assertEqual(len(jobs), 3)

    def test_future_schedule_gives_scheduled_status(self):
        settings = PublishSettings(scheduled_at="2026-06-02T09:00:00")
        jobs, _ = plan_jobs([self.clip_a], self.accounts[:1], settings, NOW, find_duplicate=lambda a, h: None)
        self.assertEqual(jobs[0].status, "scheduled")
        self.assertEqual(jobs[0].scheduled_at, "2026-06-02T09:00:00")

    def test_title_template_uses_index(self):
        settings = PublishSettings(title_template="Нарезка {n} — {name}")
        jobs, _ = plan_jobs([self.clip_a, self.clip_b], self.accounts[2:], settings, NOW,
                            find_duplicate=lambda a, h: None)
        self.assertEqual([j.title for j in jobs], ["Нарезка 1 — a", "Нарезка 2 — b"])

    def test_missing_clip_is_refused(self):
        with self.assertRaises(QueueError):
            plan_jobs([self.root / "нет.mp4"], self.accounts, PublishSettings(), NOW,
                      find_duplicate=lambda a, h: None)

    def test_duplicate_lookup_uses_database_hash(self):
        db = Database(self.root / "q.sqlite3")
        try:
            digest = file_sha256(self.clip_a)
            pid = db.add_publication("youtube", str(self.clip_a), "T", "", "private", account_id=1,
                                     file_hash=digest, status="published")
            jobs, _ = plan_jobs([self.clip_a], self.accounts[:2], PublishSettings(), NOW,
                                find_duplicate=lambda a, h: db.find_publication_by_hash(a, h))
            dup = {j.account_id: j.duplicate_of for j in jobs}
            self.assertEqual(dup, {1: pid, 2: 0})
        finally:
            db.close()


class PickNextTests(unittest.TestCase):
    def rows(self):
        return [
            {"id": 1, "status": "published", "scheduled_at": "", "created_at": "2026-05-30T10:00:00"},
            {"id": 2, "status": "queued", "scheduled_at": "", "created_at": "2026-06-01T10:00:00"},
            {"id": 3, "status": "queued", "scheduled_at": "", "created_at": "2026-06-01T09:00:00"},
            {"id": 4, "status": "scheduled", "scheduled_at": "2026-06-01T11:00:00", "created_at": "2026-05-01T00:00:00"},
            {"id": 5, "status": "scheduled", "scheduled_at": "2026-06-02T11:00:00", "created_at": "2026-05-01T00:00:00"},
            {"id": 6, "status": "cancelled", "scheduled_at": "", "created_at": "2026-04-01T00:00:00"},
        ]

    def test_oldest_queued_first_and_due_schedule_counts(self):
        self.assertEqual(pick_next(self.rows(), NOW, paused=False)["id"], 4)  # время уже пришло, но создано раньше
        rows = [r for r in self.rows() if r["id"] != 4]
        self.assertEqual(pick_next(rows, NOW, paused=False)["id"], 3)

    def test_future_schedule_is_not_picked(self):
        rows = [r for r in self.rows() if r["id"] in (5,)]
        self.assertIsNone(pick_next(rows, NOW, paused=False))

    def test_pause_blocks_new_jobs(self):
        self.assertIsNone(pick_next(self.rows(), NOW, paused=True))

    def test_empty_queue(self):
        self.assertIsNone(pick_next([], NOW, paused=False))

    def test_cancel_and_retry_rules(self):
        self.assertTrue(can_cancel("queued"))
        self.assertFalse(can_cancel("published"))
        self.assertTrue(can_retry("failed"))
        self.assertFalse(can_retry("processing"))


if __name__ == "__main__":
    unittest.main()
