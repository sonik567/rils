"""Пакет роликов с рекламой: все ролики готовы, повторный запуск берёт готовые файлы."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.ad_insert import AdSettings, render_clips_with_ads
from ai_video_editor.core.clips import ClipRequest
from ai_video_editor.core.encoders import ENCODERS
from ai_video_editor.core.export import ExportSettings  # noqa: F401 — проверяет, что модуль грузится
from tests.support import FFMPEG, FFPROBE, requires_ffmpeg

SOFTWARE_H264 = next(e for e in ENCODERS if e.name == "libx264")


def _duration(path: Path) -> float:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return float(out.strip())


@requires_ffmpeg
class AdBatchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.source = root / "source.mp4"
        self.ad = root / "ad.png"
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=360x640:r=25:d=20",
             "-f", "lavfi", "-i", "sine=frequency=330:d=20", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-shortest", str(self.source)], check=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=orange:s=200x200",
                        "-frames:v", "1", str(self.ad)], check=True)
        self.root = root

    def tearDown(self):
        self._tmp.cleanup()

    def test_batch_is_built_and_resumed(self):
        requests = [ClipRequest(0.0, 8.0, "a", 0.9, "", ()), ClipRequest(10.0, 18.0, "b", 0.8, "", ())]
        out_dir = self.root / "out"
        settings = AdSettings(midroll=str(self.ad), midroll_seconds=2.0)
        files = render_clips_with_ads(self.source, requests, out_dir, aspect="9:16", subtitles=None,
                                      settings=settings, ffmpeg=FFMPEG, ffprobe=FFPROBE,
                                      encoder=SOFTWARE_H264)
        self.assertEqual([f.name for f in files], ["clip_01.mp4", "clip_02.mp4"])
        for path in files:
            self.assertAlmostEqual(_duration(path), 10.0, delta=0.5)
        self.assertFalse((out_dir / "_base").exists())

        stamps = [f.stat().st_mtime_ns for f in files]
        again = render_clips_with_ads(self.source, requests, out_dir, aspect="9:16", subtitles=None,
                                      settings=settings, ffmpeg=FFMPEG, ffprobe=FFPROBE,
                                      encoder=SOFTWARE_H264)
        self.assertEqual([f.name for f in again], ["clip_01.mp4", "clip_02.mp4"])
        self.assertEqual([f.stat().st_mtime_ns for f in again], stamps)


if __name__ == "__main__":
    unittest.main()
