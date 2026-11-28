import json
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.encoders import (
    ENCODERS,
    EncoderCheck,
    NoEncoderError,
    choose_encoder,
    detect_encoders,
    load_or_detect,
)
from tests.support import FFMPEG, requires_ffmpeg


def _check(name: str, works: bool) -> EncoderCheck:
    enc = next(e for e in ENCODERS if e.name == name)
    return EncoderCheck(enc, compiled_in=True, works=works)


class ChooseEncoderTests(unittest.TestCase):
    def test_prefers_hardware_in_list_order(self):
        checks = [_check("h264_nvenc", True), _check("libx264", True)]
        self.assertEqual(choose_encoder(checks, "h264").name, "h264_nvenc")

    def test_skips_broken_hardware(self):
        checks = [_check("h264_nvenc", False), _check("h264_videotoolbox", False), _check("libx264", True)]
        self.assertEqual(choose_encoder(checks, "h264").name, "libx264")

    def test_user_override_used_when_working(self):
        checks = [_check("h264_nvenc", True), _check("libx264", True)]
        self.assertEqual(choose_encoder(checks, "h264", override="libx264").name, "libx264")

    def test_override_ignored_when_broken(self):
        checks = [_check("h264_nvenc", True), _check("libx264", False)]
        self.assertEqual(choose_encoder(checks, "h264", override="libx264").name, "h264_nvenc")

    def test_codec_filter(self):
        checks = [_check("hevc_nvenc", True), _check("libx264", True)]
        self.assertEqual(choose_encoder(checks, "h264").name, "libx264")
        self.assertEqual(choose_encoder(checks, "h265").name, "hevc_nvenc")

    def test_no_working_encoder_raises(self):
        with self.assertRaises(NoEncoderError):
            choose_encoder([_check("libx264", False)], "h264")


@requires_ffmpeg
class RealDetectionTests(unittest.TestCase):
    def test_software_encoders_work_everywhere(self):
        checks = {c.encoder.name: c for c in detect_encoders(FFMPEG)}
        self.assertTrue(checks["libx264"].works, checks["libx264"].message)
        self.assertTrue(checks["libx265"].works, checks["libx265"].message)

    def test_cache_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "encoders.json"
            first = load_or_detect(FFMPEG, cache)
            self.assertTrue(cache.is_file())
            data = json.loads(cache.read_text(encoding="utf-8"))
            self.assertEqual(data["ffmpeg"], FFMPEG)
            second = load_or_detect(FFMPEG, cache)
            self.assertEqual([(c.encoder.name, c.works) for c in first], [(c.encoder.name, c.works) for c in second])

    def test_corrupt_cache_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "encoders.json"
            cache.write_text("{broken", encoding="utf-8")
            checks = load_or_detect(FFMPEG, cache)
            self.assertTrue(any(c.works for c in checks))


if __name__ == "__main__":
    unittest.main()
