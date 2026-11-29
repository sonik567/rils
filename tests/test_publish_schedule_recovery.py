"""Расписание публикаций: пропущенные задания при запуске, предупреждение при закрытии."""
import unittest
from datetime import datetime, timedelta

from ai_video_editor.core.publish_queue import (
    MISSED_AFTER,
    can_retry,
    pending_work,
    startup_plan,
)

NOW = datetime(2026, 11, 29, 20, 0, 0)


def _row(pid, status, when=None):
    return {"id": pid, "status": status, "scheduled_at": when.isoformat(timespec="minutes") if when else ""}


class StartupPlanTests(unittest.TestCase):
    def test_recently_due_scheduled_job_goes_to_queue(self):
        when = NOW - timedelta(minutes=10)
        self.assertEqual(startup_plan([_row(1, "scheduled", when)], NOW), {1: "queued"})

    def test_long_overdue_job_is_marked_missed_not_published(self):
        when = NOW - MISSED_AFTER - timedelta(minutes=1)
        self.assertEqual(startup_plan([_row(2, "scheduled", when)], NOW), {2: "missed"})

    def test_future_job_is_left_alone(self):
        when = NOW + timedelta(hours=3)
        self.assertEqual(startup_plan([_row(3, "scheduled", when)], NOW), {})

    def test_only_scheduled_rows_are_touched(self):
        rows = [_row(4, "queued"), _row(5, "published"), _row(6, "failed"), _row(7, "missed")]
        self.assertEqual(startup_plan(rows, NOW), {})

    def test_scheduled_without_time_is_treated_as_due_and_recent(self):
        self.assertEqual(startup_plan([_row(8, "scheduled", None)], NOW), {8: "queued"})

    def test_boundary_exactly_at_grace_is_still_queued(self):
        when = NOW - MISSED_AFTER
        self.assertEqual(startup_plan([_row(9, "scheduled", when)], NOW), {9: "queued"})


class PendingWorkTests(unittest.TestCase):
    def test_counts_queued_scheduled_paused_and_processing(self):
        rows = [_row(1, "queued"), _row(2, "scheduled"), _row(3, "paused"), _row(4, "processing"),
                _row(5, "published"), _row(6, "failed"), _row(7, "missed")]
        self.assertEqual(pending_work(rows), 4)

    def test_nothing_pending_means_no_warning(self):
        self.assertEqual(pending_work([_row(1, "published"), _row(2, "cancelled")]), 0)


class MissedRetryTests(unittest.TestCase):
    def test_missed_job_can_be_retried(self):
        self.assertTrue(can_retry("missed"))
        self.assertTrue(can_retry("failed"))
        self.assertFalse(can_retry("published"))


if __name__ == "__main__":
    unittest.main()
