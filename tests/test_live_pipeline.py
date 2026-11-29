import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.live import LiveError, LiveRecorder
from ai_video_editor.core.live_pipeline import DetectorConfig, LivePipeline, MomentDetector, segment_level
from ai_video_editor.core.media import probe
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


class MomentDetectorTests(unittest.TestCase):
    def _feed(self, levels, **cfg):
        det = MomentDetector(DetectorConfig(**cfg))
        out = []
        for i, level in enumerate(levels):
            moment = det.feed(i * 2.0, i * 2.0 + 2.0, level)
            if moment:
                out.append(moment)
        return out

    def test_loud_segment_above_median_is_a_moment(self):
        moments = self._feed([-30, -30, -29, -31, -8, -30])
        self.assertEqual(len(moments), 1)
        self.assertAlmostEqual(moments[0].start, 8.0)
        self.assertGreater(moments[0].level_db, moments[0].baseline_db + 6)

    def test_quiet_segments_never_fire(self):
        self.assertEqual(self._feed([-30, -29, -31, -30, -28]), [])

    def test_no_moment_before_enough_history(self):
        self.assertEqual(self._feed([-30, -5]), [])

    def test_floor_blocks_loud_relative_noise(self):
        # Фон -60 dB, сегмент -50 dB: это +10 dB к фону, но ниже порога тишины.
        self.assertEqual(self._feed([-60, -60, -60, -50], floor_db=-40), [])

    def test_cooldown_skips_events_too_close_to_the_last_one(self):
        levels = [-30, -30, -30, -5, -5, -30, -30, -30, -5]  # громкие сегменты на 6, 8 и 16 с
        moments = self._feed(levels, cooldown=10.0)
        self.assertEqual([m.start for m in moments], [6.0, 16.0])  # 8 с отброшено: прошло только 2 с
        self.assertEqual(len(self._feed(levels, cooldown=30.0)), 1)


@requires_ffmpeg
class SegmentLevelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _tone(self, name, volume):
        path = self.root / name
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=2", "-af", f"volume={volume}",
                        "-c:a", "aac", str(path)], check=True, timeout=60)
        return path

    def test_louder_file_has_higher_level(self):
        quiet = segment_level(self._tone("q.m4a", 0.05), FFMPEG)
        loud = segment_level(self._tone("l.m4a", 2.0), FFMPEG)
        self.assertIsNotNone(quiet)
        self.assertGreater(loud - quiet, 10)

    def test_no_audio_returns_none(self):
        path = self.root / "video.mp4"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "testsrc=duration=1:size=64x64:rate=10", "-c:v", "libx264", "-an",
                        str(path)], check=True, timeout=60)
        self.assertIsNone(segment_level(path, FFMPEG))


class PipelineConfigTests(unittest.TestCase):
    def test_buffer_too_small_for_window_is_refused(self):
        rec = LiveRecorder("http://example.invalid/x.m3u8", Path(tempfile.gettempdir()) / "unused_live",
                           FFMPEG, segment_seconds=4, buffer_seconds=20)
        with self.assertRaises(LiveError):
            LivePipeline(rec, Path(tempfile.gettempdir()) / "unused_clips", FFMPEG, SOFTWARE_H264,
                         ExportSettings(), pre_roll=15, post_roll=10)


@requires_ffmpeg
class LivePipelineTests(unittest.TestCase):
    """Локальный файл читается как поток: тихо, а с 12 по 14 секунду громко. Должен появиться один клип."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "stream.mp4"
        subprocess.run([
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=30",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=30",
            "-filter:a", "volume='if(between(t,12,14),8,0.05)':eval=frame",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "25", "-keyint_min", "25", "-sc_threshold", "0",
            "-c:a", "aac", "-shortest", str(self.source),
        ], check=True, timeout=120)

    def tearDown(self):
        self._tmp.cleanup()

    def test_loud_moment_becomes_one_clip_with_window(self):
        rec = LiveRecorder(str(self.source), self.root / "rec", FFMPEG, segment_seconds=2, buffer_seconds=0,
                           max_reconnects=0, reconnect_delay=0.2)
        clips: list[Path] = []
        pipe = LivePipeline(rec, self.root / "clips", FFMPEG, SOFTWARE_H264, ExportSettings(short_side=720),
                            pre_roll=3.0, post_roll=3.0,
                            detector=DetectorConfig(threshold_db=6.0, baseline_count=8, cooldown=30),
                            on_clip=clips.append, poll_seconds=0.2)
        pipe.start()
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and not clips:
                time.sleep(0.3)
        finally:
            pipe.stop()
        self.assertEqual(len(clips), 1, pipe.state)
        self.assertEqual(pipe.state.moments, 1)
        info = probe(clips[0], FFPROBE)
        self.assertAlmostEqual(info.duration, 8.0, delta=1.0)  # 12-3 .. 14+3
        self.assertTrue(info.has_audio)

    def test_finish_hook_receives_raw_clip_and_its_result_is_reported(self):
        rec = LiveRecorder(str(self.source), self.root / "rec2", FFMPEG, segment_seconds=2, buffer_seconds=0,
                           max_reconnects=0, reconnect_delay=0.2)
        seen = []

        def finish(raw, final):
            seen.append(raw.name)
            final.write_bytes(raw.read_bytes())
            return final

        clips: list[Path] = []
        pipe = LivePipeline(rec, self.root / "clips2", FFMPEG, SOFTWARE_H264, ExportSettings(short_side=720),
                            pre_roll=3.0, post_roll=3.0, finish=finish, on_clip=clips.append,
                            poll_seconds=0.2)
        pipe.start()
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and not clips:
                time.sleep(0.3)
        finally:
            pipe.stop()
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].endswith("_raw.mp4"))
        self.assertEqual(clips[0].name, "moment_0001.mp4")
        self.assertIn(str(clips[0]), pipe.state.clip_files)


if __name__ == "__main__":
    unittest.main()
