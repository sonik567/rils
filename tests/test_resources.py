import tempfile
import threading
import time
import unittest
from pathlib import Path

from ai_video_editor.core.clips import ClipRequest, render_separate_clips
from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings, Segment, export
from ai_video_editor.core.process import Cancelled
from ai_video_editor.core.resources import (
    JobLimiter,
    ResourceGovernor,
    ResourceSettings,
    effective_parallel,
    effective_threads,
    limited,
)
from tests.support import FFMPEG, FixtureCase, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


class FakeSampler:
    """Возвращает заранее заданные замеры по очереди, последний повторяется."""

    def __init__(self, values):
        self.values = list(values)
        self.index = 0

    def __call__(self):
        value = self.values[min(self.index, len(self.values) - 1)]
        self.index += 1
        return value


def _governor(samples, settings=None, cores=8):
    return ResourceGovernor(settings or ResourceSettings(mode="auto", cpu_threshold=80, memory_threshold=80),
                            sampler=FakeSampler(samples), cores=cores)


class SettingsTests(unittest.TestCase):
    def test_defaults_and_roundtrip(self):
        s = ResourceSettings(mode="manual", max_threads=4, max_parallel=2, cpu_threshold=70, memory_threshold=75)
        self.assertEqual(ResourceSettings.from_dict(s.to_dict()), s)
        self.assertEqual(ResourceSettings.from_dict(None), ResourceSettings())

    def test_invalid_values_fall_back_to_defaults_when_loaded(self):
        self.assertEqual(ResourceSettings.from_dict({"mode": "turbo"}), ResourceSettings())
        self.assertEqual(ResourceSettings.from_dict({"max_threads": 999}), ResourceSettings())

    def test_validation(self):
        with self.assertRaises(ValueError):
            ResourceSettings(mode="fast")
        with self.assertRaises(ValueError):
            ResourceSettings(max_parallel=0)
        with self.assertRaises(ValueError):
            ResourceSettings(cpu_threshold=10)


class EffectiveLimitTests(unittest.TestCase):
    def test_auto_threads_leave_one_core_free(self):
        self.assertEqual(effective_threads(ResourceSettings(), cores=8, reduced=False), 7)
        self.assertEqual(effective_threads(ResourceSettings(), cores=2, reduced=False), 1)

    def test_manual_threads_are_capped_by_cores(self):
        s = ResourceSettings(mode="manual", max_threads=16)
        self.assertEqual(effective_threads(s, cores=8, reduced=False), 8)

    def test_reduced_halves_threads_and_forces_one_job(self):
        s = ResourceSettings(max_threads=6, max_parallel=4)
        self.assertEqual(effective_threads(s, cores=8, reduced=True), 3)
        self.assertEqual(effective_parallel(s, reduced=True), 1)
        self.assertEqual(effective_parallel(s, reduced=False), 4)


class AutomaticModeTests(unittest.TestCase):
    def test_single_spike_does_not_reduce(self):
        g = _governor([(95, 10), (10, 10), (10, 10)])
        g.sample()
        self.assertFalse(g.snapshot().reduced)
        g.sample()
        g.sample()
        self.assertFalse(g.snapshot().reduced)

    def test_two_high_samples_reduce_and_three_low_restore(self):
        g = _governor([(90, 10), (90, 10), (10, 10), (10, 10), (10, 10)])
        g.sample()
        self.assertFalse(g.snapshot().reduced)
        g.sample()
        self.assertTrue(g.snapshot().reduced)
        self.assertEqual(g.snapshot().threads, 3)
        g.sample()
        g.sample()
        self.assertTrue(g.snapshot().reduced)  # ещё нет трёх спокойных замеров
        g.sample()
        self.assertFalse(g.snapshot().reduced)

    def test_hysteresis_band_keeps_reduced_state(self):
        # порог 80, гистерезис 15: 70 и выше ещё не считается спокойным
        g = _governor([(90, 10), (90, 10), (72, 10), (72, 10), (72, 10), (72, 10)])
        g.sample()
        g.sample()
        for _ in range(4):
            g.sample()
        self.assertTrue(g.snapshot().reduced)

    def test_memory_pressure_also_reduces(self):
        g = _governor([(10, 92), (10, 92)])
        g.sample()
        g.sample()
        self.assertTrue(g.snapshot().reduced)

    def test_manual_mode_never_reduces(self):
        g = _governor([(99, 99)] * 5, settings=ResourceSettings(mode="manual"))
        for _ in range(5):
            g.sample()
        snap = g.snapshot()
        self.assertFalse(snap.reduced)
        self.assertEqual(snap.parallel, 1)

    def test_parallel_limit_follows_state(self):
        g = _governor([(90, 10), (90, 10)], settings=ResourceSettings(max_parallel=3, cpu_threshold=80))
        g.sample()
        self.assertEqual(g.limiter.limit, 3)
        g.sample()
        self.assertEqual(g.limiter.limit, 1)

    def test_snapshot_description_is_readable(self):
        g = _governor([(42, 33)])
        g.sample()
        text = g.snapshot().describe()
        self.assertIn("CPU 42%", text)
        self.assertIn("RAM 33%", text)


class LimiterTests(unittest.TestCase):
    def test_slot_is_released_after_failure(self):
        limiter = JobLimiter(1)
        governor = ResourceGovernor(sampler=lambda: (0, 0), cores=2)
        governor.limiter = limiter

        def boom(_report, _cancel):
            raise RuntimeError("x")

        with self.assertRaises(RuntimeError):
            limited(governor, boom)(lambda *_: None, threading.Event())
        self.assertEqual(limiter.active, 0)

    def test_second_job_waits_until_first_finishes(self):
        limiter = JobLimiter(1)
        limiter.acquire()
        started = threading.Event()

        def second():
            limiter.acquire()
            started.set()
            limiter.release()

        t = threading.Thread(target=second)
        t.start()
        time.sleep(0.3)
        self.assertFalse(started.is_set())
        self.assertEqual(limiter.waiting, 1)
        limiter.release()
        t.join(5)
        self.assertTrue(started.is_set())

    def test_cancel_stops_waiting_quickly(self):
        limiter = JobLimiter(1)
        limiter.acquire()
        cancel = threading.Event()
        errors = []

        def waiter():
            try:
                limiter.acquire(cancel)
            except Cancelled:
                errors.append("cancelled")

        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.1)
        began = time.monotonic()
        cancel.set()
        t.join(2)
        self.assertLess(time.monotonic() - began, 1.0)
        self.assertEqual(errors, ["cancelled"])
        self.assertEqual(limiter.waiting, 0)
        limiter.release()


@requires_ffmpeg
class ThreadsAndResumeTests(FixtureCase):
    def test_export_with_thread_limit_produces_file(self):
        out = Path(self._tmp) / "threads.mp4"
        export([Segment(str(self.fixtures.video_av), "video", 0.0, 1.0, has_audio=True)],
               ExportSettings(short_side=720, fps=30), SOFTWARE_H264, out, FFMPEG, threads=1)
        self.assertTrue(out.exists())
        self.assertGreater(out.stat().st_size, 0)

    def test_batch_resume_skips_finished_clips(self):
        out_dir = Path(self._tmp) / "batch"
        requests = [ClipRequest(0.0, 1.0), ClipRequest(1.0, 2.0)]
        render_separate_clips(self.fixtures.video_av, requests, out_dir, aspect="9:16", mode="blur")
        first_mtime = (out_dir / "clip_01.mp4").stat().st_mtime_ns

        messages = []
        files = render_separate_clips(self.fixtures.video_av, requests, out_dir, aspect="9:16", mode="blur",
                                      resume=True, on_progress=lambda _f, text: messages.append(text))
        self.assertEqual([f.name for f in files], ["clip_01.mp4", "clip_02.mp4"])
        self.assertTrue(any("уже готов" in m for m in messages))
        self.assertEqual((out_dir / "clip_01.mp4").stat().st_mtime_ns, first_mtime)

    def test_resume_rerenders_when_boundaries_changed(self):
        out_dir = Path(self._tmp) / "changed"
        render_separate_clips(self.fixtures.video_av, [ClipRequest(0.0, 1.0)], out_dir, aspect="9:16", mode="blur")
        messages = []
        render_separate_clips(self.fixtures.video_av, [ClipRequest(0.0, 1.5)], out_dir, aspect="9:16", mode="blur",
                              resume=True, on_progress=lambda _f, text: messages.append(text))
        self.assertFalse(any("уже готов" in m for m in messages))


if __name__ == "__main__":
    unittest.main()
