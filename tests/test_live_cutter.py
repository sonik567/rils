"""Живой нарезчик моментов. Настоящий HLS-эфир пишется ffmpeg в реальном времени.

Анализ подменён: он возвращает фиксированный момент в каждом куске (речевые модели в тестах
не нужны). Проверяется всё остальное: куски, вырезка роликов, отсутствие сохранённого эфира.
"""
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from ai_video_editor.core.analysis import Candidate
from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.live import LiveError, LiveRecorder
from ai_video_editor.core.live_cutter import CutterConfig, LiveMomentCutter
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


def _fake_analyze(chunk, cache_root, cancel):
    """Один момент в каждом куске: локальные секунды 3–13, оценка 0.9."""
    return ([Candidate(start=3.0, end=13.0, score=0.9, title="Тест", hook="", text="тест")], "ru")


def _duration(path: Path) -> float:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return float(out.strip())


class CutterConfigTests(unittest.TestCase):
    def test_chunk_must_be_long_enough(self):
        with self.assertRaises(LiveError):
            CutterConfig(chunk_seconds=10).validate()

    def test_overlap_must_be_smaller_than_chunk(self):
        with self.assertRaises(LiveError):
            CutterConfig(chunk_seconds=30, overlap_seconds=30).validate()

    def test_target_range_is_checked(self):
        with self.assertRaises(LiveError):
            CutterConfig(target_seconds=5).validate()

    def test_small_buffer_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = LiveRecorder("http://127.0.0.1:9/none.m3u8", Path(tmp) / "buf", FFMPEG, buffer_seconds=40)
            with self.assertRaises(LiveError):
                LiveMomentCutter(rec, Path(tmp) / "clips", Path(tmp) / "cache", FFMPEG, SOFTWARE_H264,
                                 ExportSettings(short_side=720), CutterConfig(chunk_seconds=20, overlap_seconds=5),
                                 None, lambda _p: None)


class ChooseTests(unittest.TestCase):
    """Выбор моментов без ffmpeg: лучший по оценке, без повторов и ниже порога не берётся."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        rec = LiveRecorder("http://127.0.0.1:9/none.m3u8", root / "buf", FFMPEG, buffer_seconds=200)
        self.cutter = LiveMomentCutter(rec, root / "clips", root / "cache", FFMPEG, SOFTWARE_H264,
                                       ExportSettings(short_side=720),
                                       CutterConfig(chunk_seconds=60, overlap_seconds=10, per_chunk=1,
                                                    min_score=0.5), None, lambda _p: None)

    def tearDown(self):
        self._tmp.cleanup()

    def cand(self, start, end, score):
        return Candidate(start=start, end=end, score=score, title="t", hook="", text="")

    def test_best_moment_is_chosen(self):
        picked = self.cutter._choose([self.cand(5, 20, 0.6), self.cand(30, 45, 0.9)], chunk_start=0)
        self.assertEqual([c.score for c in picked], [0.9])

    def test_below_threshold_is_skipped(self):
        self.assertEqual(self.cutter._choose([self.cand(5, 20, 0.2)], chunk_start=0), [])

    def test_moment_already_cut_is_not_taken_again(self):
        self.cutter._cut_ranges.append((100.0, 115.0))
        self.assertEqual(self.cutter._choose([self.cand(5, 20, 0.9)], chunk_start=100), [])


@requires_ffmpeg
class LiveCutterRunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.live_dir = self.root / "live"
        self.live_dir.mkdir()
        self.playlist = self.live_dir / "live.m3u8"
        self.writer = subprocess.Popen(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-re",
             "-f", "lavfi", "-i", "color=c=green:s=320x240:r=25",
             "-f", "lavfi", "-i", "sine=frequency=440",
             "-t", "90", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-g", "50", "-keyint_min", "50", "-sc_threshold", "0",
             "-c:a", "aac", "-f", "hls", "-hls_time", "2", "-hls_list_size", "8",
             "-hls_flags", "delete_segments", str(self.playlist)],
        )

    def tearDown(self):
        self.writer.kill()
        self.writer.wait(5)
        self._tmp.cleanup()

    def test_moments_are_cut_saved_and_stream_is_not_kept(self):
        end = time.monotonic() + 15
        while time.monotonic() < end and not self.playlist.exists():
            time.sleep(0.2)
        rec = LiveRecorder(str(self.playlist), self.root / "buffer", FFMPEG,
                           segment_seconds=2, buffer_seconds=120, max_reconnects=1, reconnect_delay=0.5)
        clips_dir = self.root / "library"
        received = []
        messages = []
        cutter = LiveMomentCutter(
            rec, clips_dir, self.root / "cache", FFMPEG, SOFTWARE_H264, ExportSettings(short_side=720, fps=30),
            CutterConfig(chunk_seconds=20, overlap_seconds=5, per_chunk=1, target_seconds=10, subtitles=False),
            None, received.append, messages.append, analyze=_fake_analyze, poll_seconds=0.5,
        )
        cutter.start()
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and len(received) < 2:
                time.sleep(0.5)
        finally:
            cutter.stop()

        self.assertGreaterEqual(len(received), 2, f"роликов мало: {messages}")
        for clip in received:
            self.assertTrue(clip.exists())
            self.assertAlmostEqual(_duration(clip), 10.0, delta=1.0)
        # Эфир не сохраняется: буфер и временные куски удалены, в папке библиотеки только ролики.
        self.assertFalse(rec.workdir.exists())
        self.assertEqual(sorted(p.suffix for p in clips_dir.iterdir()), [".mp4"] * len(received))
        self.assertEqual(len({p.name for p in clips_dir.iterdir()}), len(received))


if __name__ == "__main__":
    unittest.main()
