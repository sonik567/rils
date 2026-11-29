"""Live split на настоящих живых потоках: два HLS-источника, ffmpeg пишет их в реальном времени.

Источники разного цвета (красный и синий). Если сплит собран верно, верхняя половина кадра
красная, нижняя синяя, а длительность близка к запрошенной.
"""
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.live import LiveError, LiveRecorder
from ai_video_editor.core.live_split import common_window, split_last
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


def _wait(predicate, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.2)
    return False


def _start_writer(playlist: Path, colour: str, tone: int) -> subprocess.Popen:
    return subprocess.Popen(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-re",
         "-f", "lavfi", "-i", f"color=c={colour}:s=320x240:r=25",
         "-f", "lavfi", "-i", f"sine=frequency={tone}",
         "-t", "60", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-g", "50", "-keyint_min", "50", "-sc_threshold", "0",
         "-c:a", "aac", "-f", "hls", "-hls_time", "2", "-hls_list_size", "8",
         "-hls_flags", "delete_segments", str(playlist)],
    )


def _pixel_rgb(path: Path, x_frac: float, y_frac: float, t: float = 1.0) -> tuple[int, int, int]:
    """Цвет точки кадра: берём кадр в момент t и уменьшаем до 54x96 для простого чтения."""
    raw = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", str(path),
         "-frames:v", "1", "-vf", "scale=54:96", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True, capture_output=True,
    ).stdout
    x = int(x_frac * 53)
    y = int(y_frac * 95)
    offset = (y * 54 + x) * 3
    return raw[offset], raw[offset + 1], raw[offset + 2]


def _duration(path: Path) -> float:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return float(out.strip())


@requires_ffmpeg
class LiveSplitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.red_dir = self.root / "red"
        self.blue_dir = self.root / "blue"
        self.red_dir.mkdir()
        self.blue_dir.mkdir()
        self.writers = [
            _start_writer(self.red_dir / "live.m3u8", "red", 440),
            _start_writer(self.blue_dir / "live.m3u8", "blue", 660),
        ]
        self.assertTrue(_wait(lambda: (self.red_dir / "live.m3u8").exists()
                              and (self.blue_dir / "live.m3u8").exists(), 15), "живые потоки не появились")

    def tearDown(self):
        for proc in self.writers:
            proc.kill()
            proc.wait(5)
            if proc.stderr:
                proc.stderr.close()
        self._tmp.cleanup()

    def _recorders(self):
        red = LiveRecorder(str(self.red_dir / "live.m3u8"), self.root / "rec_red", FFMPEG,
                           segment_seconds=2, buffer_seconds=0, max_reconnects=1, reconnect_delay=0.5)
        blue = LiveRecorder(str(self.blue_dir / "live.m3u8"), self.root / "rec_blue", FFMPEG,
                            segment_seconds=2, buffer_seconds=0, max_reconnects=1, reconnect_delay=0.5)
        return red, blue

    def test_common_window_needs_both_buffers(self):
        red, blue = self._recorders()
        with self.assertRaises(LiveError):
            common_window(red, blue, 6)

    def test_split_last_builds_top_red_bottom_blue(self):
        red, blue = self._recorders()
        red.start()
        blue.start()
        try:
            self.assertTrue(_wait(lambda: len(red.read_index()) >= 4 and len(blue.read_index()) >= 4, 40),
                            "буферы не заполнились")
            out = self.root / "split.mp4"
            settings = ExportSettings(aspect="9:16", short_side=720, fps=30)
            split_last(red, blue, 6.0, out, settings, SOFTWARE_H264, FFMPEG, layout="top_bottom",
                       work_dir=self.root / "work")
            self.assertTrue(out.exists())
            self.assertGreater(_duration(out), 3.0)
            top = _pixel_rgb(out, 0.5, 0.2)
            bottom = _pixel_rgb(out, 0.5, 0.8)
            self.assertGreater(top[0], 150, f"верх должен быть красным, получено {top}")
            self.assertLess(top[2], 100)
            self.assertGreater(bottom[2], 150, f"низ должен быть синим, получено {bottom}")
            self.assertLess(bottom[0], 100)
        finally:
            red.stop()
            blue.stop()


if __name__ == "__main__":
    unittest.main()
