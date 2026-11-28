"""Общие фикстуры: генерируем тестовые медиафайлы настоящим ffmpeg."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.app_platform.binaries import find_tool

FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


def requires_ffmpeg(test):
    return unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe не найдены")(test)


def _run(args: list[str]) -> None:
    subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-y", "-v", "error", *args], check=True)


class MediaFixtures:
    """Набор файлов, созданных один раз на класс тестов."""

    def __init__(self, root: Path) -> None:
        self.root = root
        # 3 с, 640x360, 25 fps, со звуком
        self.video_av = root / "av.mp4"
        _run([
            "-f", "lavfi", "-i", "testsrc=duration=3:size=640x360:rate=25",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(self.video_av),
        ])  # fmt: skip
        # 2 с, 1280x720, 25 fps, без звука
        self.video_silent = root / "silent.mp4"
        _run([
            "-f", "lavfi", "-i", "testsrc2=duration=2:size=1280x720:rate=25",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(self.video_silent),
        ])
        self.image = root / "still.png"
        _run(["-f", "lavfi", "-i", "color=c=red:size=800x600", "-frames:v", "1", str(self.image)])
        self.audio = root / "tone.wav"
        _run(["-f", "lavfi", "-i", "sine=frequency=220:duration=2", str(self.audio)])
        self.not_media = root / "notes.txt"
        self.not_media.write_text("hello", encoding="utf-8")


class FixtureCase(unittest.TestCase):
    """Создаёт фикстуры один раз для класса и удаляет их после."""

    fixtures: MediaFixtures

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        if not (FFMPEG and FFPROBE):
            return
        cls._tmp = tempfile.mkdtemp(prefix="aive-test-")
        cls.fixtures = MediaFixtures(Path(cls._tmp))

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "_tmp", None):
            shutil.rmtree(cls._tmp, ignore_errors=True)
        super().tearDownClass()
