import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.live import LiveError, LiveRecorder, resolve_stream
from ai_video_editor.core.media import probe
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


def _wait(predicate, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.2)
    return False


@requires_ffmpeg
class LiveRecordingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.live_dir = self.root / "live"
        self.live_dir.mkdir()
        self.playlist = self.live_dir / "live.m3u8"
        # Настоящий живой поток: ffmpeg пишет HLS в реальном времени и удаляет старые сегменты.
        self.writer = subprocess.Popen(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-re",
             "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
             "-f", "lavfi", "-i", "sine=frequency=440",
             "-t", "60", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-g", "50", "-keyint_min", "50", "-sc_threshold", "0",  # ключевой кадр каждые 2 с
             "-c:a", "aac", "-f", "hls", "-hls_time", "2", "-hls_list_size", "8",
             "-hls_flags", "delete_segments", str(self.playlist)],
        )
        self.assertTrue(_wait(lambda: self.playlist.exists(), 15), "живой поток не появился")

    def tearDown(self):
        self.writer.kill()
        self.writer.wait(5)
        if self.writer.stderr:
            self.writer.stderr.close()
        self._tmp.cleanup()

    def test_record_segments_and_cut_clip_from_buffer(self):
        workdir = self.root / "rec"
        rec = LiveRecorder(str(self.playlist), workdir, FFMPEG, segment_seconds=2, buffer_seconds=0,
                           max_reconnects=1, reconnect_delay=0.5)
        rec.start()
        try:
            self.assertTrue(_wait(lambda: len(rec.read_index()) >= 3, 30), rec.state)
        finally:
            rec.stop()
        self.assertEqual(rec.state.status, "stopped")
        segs = rec.read_index()
        self.assertGreaterEqual(len(segs), 3)
        for a, b in zip(segs, segs[1:]):
            self.assertLessEqual(a.end, b.start + 0.5)
        out = self.root / "clip.mp4"
        rec.clip_last(3.0, out, ExportSettings(short_side=720), SOFTWARE_H264, FFMPEG)
        info = probe(out, FFPROBE)
        self.assertAlmostEqual(info.duration, 3.0, delta=2.5)  # граница по сегментам
        self.assertEqual((info.width, info.height), (720, 1280))

    def test_buffer_is_trimmed_to_window(self):
        workdir = self.root / "buf"
        rec = LiveRecorder(str(self.playlist), workdir, FFMPEG, segment_seconds=2, buffer_seconds=4,
                           max_reconnects=1, reconnect_delay=0.5)
        rec.start()
        try:
            # Сегменты создаются и сразу удаляются за пределами окна, поэтому ждём по нумерации.
            self.assertTrue(_wait(lambda: rec._next_index >= 6, 40), rec.state)
        finally:
            rec.stop()
        segs = rec.read_index()
        self.assertTrue(segs, "буфер не должен быть пустым")
        total = segs[-1].end - segs[0].start
        self.assertLessEqual(total, 4 + 2 + 0.5)
        self.assertFalse((workdir / "seg_000000.ts").exists(), "самый старый сегмент должен быть удалён")

    def test_missing_source_fails_without_hanging(self):
        rec = LiveRecorder(str(self.root / "missing.m3u8"), self.root / "miss", FFMPEG, segment_seconds=2,
                           max_reconnects=0, reconnect_delay=0.2)
        rec.start()
        self.assertTrue(_wait(lambda: rec.state.status == "failed", 15), rec.state)
        rec.stop()

    def test_clip_without_segments_is_an_error(self):
        rec = LiveRecorder(str(self.playlist), self.root / "empty", FFMPEG)
        with self.assertRaises(LiveError):
            rec.clip_last(5, self.root / "x.mp4", ExportSettings(), SOFTWARE_H264, FFMPEG)


class ResolveTests(unittest.TestCase):
    def test_direct_playlist_and_local_paths_are_returned_as_is(self):
        self.assertEqual(resolve_stream("https://example.com/a/live.m3u8?x=1"), "https://example.com/a/live.m3u8?x=1")
        self.assertEqual(resolve_stream("/tmp/live.m3u8"), "/tmp/live.m3u8")


if __name__ == "__main__":
    unittest.main()


@requires_ffmpeg
class LiveReconnectTimelineTests(unittest.TestCase):
    """Локальный файл заканчивается, и запись переподключается с нуля. Время должно продолжаться."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.clip = self.root / "src.mp4"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "testsrc=size=160x120:rate=25:duration=5", "-f", "lavfi",
                        "-i", "sine=frequency=330:duration=5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-g", "25", "-keyint_min", "25", "-sc_threshold", "0", "-c:a", "aac",
                        "-shortest", str(self.clip)], check=True, timeout=120)

    def tearDown(self):
        self._tmp.cleanup()

    def test_timeline_keeps_growing_across_restarts(self):
        rec = LiveRecorder(str(self.clip), self.root / "rec", FFMPEG, segment_seconds=2, buffer_seconds=0,
                           max_reconnects=3, reconnect_delay=0.2)
        rec.start()
        try:
            self.assertTrue(_wait(lambda: rec.available_end() > 9.0, 60), rec.state)
        finally:
            rec.stop()
        segs = rec.read_index()
        self.assertGreaterEqual(len(segs), 4)
        for before, after in zip(segs, segs[1:]):
            self.assertLessEqual(before.end, after.start + 0.05)  # без наложения и без возврата к нулю
        self.assertGreater(segs[-1].end, 9.0)
        self.assertTrue((self.root / "rec" / "timeline.csv").exists())
