import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.importer import collect_media_files
from ai_video_editor.core.media import IMAGE_DEFAULT_DURATION, MediaError, make_thumbnail, probe
from tests.support import FFMPEG, FFPROBE, FixtureCase, requires_ffmpeg


@requires_ffmpeg
class ProbeTests(FixtureCase):
    def test_video_with_audio(self):
        info = probe(self.fixtures.video_av, FFPROBE)
        self.assertEqual(info.kind, "video")
        self.assertAlmostEqual(info.duration, 3.0, delta=0.1)
        self.assertEqual((info.width, info.height), (640, 360))
        self.assertAlmostEqual(info.fps, 25.0, places=2)
        self.assertTrue(info.has_audio)

    def test_silent_video(self):
        info = probe(self.fixtures.video_silent, FFPROBE)
        self.assertEqual((info.width, info.height), (1280, 720))
        self.assertFalse(info.has_audio)

    def test_image_gets_default_duration(self):
        info = probe(self.fixtures.image, FFPROBE)
        self.assertEqual(info.kind, "image")
        self.assertEqual(info.duration, IMAGE_DEFAULT_DURATION)
        self.assertEqual((info.width, info.height), (800, 600))

    def test_audio_only(self):
        info = probe(self.fixtures.audio, FFPROBE)
        self.assertEqual(info.kind, "audio")
        self.assertAlmostEqual(info.duration, 2.0, delta=0.1)

    def test_unsupported_extension_raises(self):
        with self.assertRaises(MediaError):
            probe(self.fixtures.not_media, FFPROBE)

    def test_broken_file_raises(self):
        broken = Path(self.fixtures.root) / "broken.mp4"
        broken.write_bytes(b"not a video at all" * 100)
        with self.assertRaises(MediaError):
            probe(broken, FFPROBE)

    def test_thumbnail_created_and_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = probe(self.fixtures.video_av, FFPROBE)
            thumb = make_thumbnail(info, FFMPEG, Path(tmp))
            self.assertIsNotNone(thumb)
            self.assertTrue(thumb.is_file())
            self.assertEqual(make_thumbnail(info, FFMPEG, Path(tmp)), thumb)

    def test_audio_has_no_thumbnail(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = probe(self.fixtures.audio, FFPROBE)
            self.assertIsNone(make_thumbnail(info, FFMPEG, Path(tmp)))


class ImporterTests(unittest.TestCase):
    def test_folder_is_scanned_recursively_and_filters_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / "a.mp4").write_bytes(b"x")
            (root / "sub" / "b.JPG").write_bytes(b"x")
            (root / "sub" / "readme.md").write_text("x", encoding="utf-8")
            files, skipped = collect_media_files([root])
            self.assertEqual(sorted(f.name for f in files), ["a.mp4", "b.JPG"])
            self.assertEqual(skipped, [])

    def test_explicit_unsupported_file_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "doc.pdf"
            doc.write_bytes(b"x")
            files, skipped = collect_media_files([doc])
            self.assertEqual(files, [])
            self.assertEqual(len(skipped), 1)

    def test_duplicates_are_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "c.mp4"
            clip.write_bytes(b"x")
            files, _ = collect_media_files([clip, clip, Path(tmp)])
            self.assertEqual(len(files), 1)


if __name__ == "__main__":
    unittest.main()


@requires_ffmpeg
class AnalyzeFilesTests(FixtureCase):
    def test_good_and_bad_files_are_separated(self):
        from ai_video_editor.core.importer import analyze_files

        bad = Path(self.fixtures.root) / "bad.mp4"
        bad.write_bytes(b"garbage" * 50)
        with tempfile.TemporaryDirectory() as tmp:
            progress: list[float] = []
            results, errors = analyze_files(
                [self.fixtures.video_av, bad, self.fixtures.image],
                FFPROBE,
                FFMPEG,
                Path(tmp),
                report=lambda frac, _msg: progress.append(frac),
            )
        self.assertEqual([r.info.kind for r in results], ["video", "image"])
        self.assertTrue(all(r.thumb_path for r in results))
        self.assertEqual(len(errors), 1)
        self.assertEqual(progress[-1], 1.0)

    def test_cancel_stops_analysis(self):
        import threading

        from ai_video_editor.core.importer import analyze_files
        from ai_video_editor.core.process import Cancelled

        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(Cancelled):
                analyze_files([self.fixtures.image], FFPROBE, FFMPEG, Path(tmp), cancel=cancel)
