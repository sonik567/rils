import json
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.analysis import CACHE_VERSION, transcript_file
from ai_video_editor.core.clips import render_subtitled
from ai_video_editor.core.media import probe
from ai_video_editor.core.subtitles import preset_style
from ai_video_editor.core.timeline import Timeline, TimelineItem
from ai_video_editor.core.timeline_subtitles import timeline_words
from tests.support import FFMPEG, FFPROBE, FixtureCase, requires_ffmpeg


def _write_transcript(media: Path, cache_root: Path, words: list[dict]) -> None:
    path = transcript_file(media, cache_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": CACHE_VERSION,
        "language": "ru",
        "segments": [{"start": 0.0, "end": 3.0, "text": " ".join(w["word"] for w in words), "words": words}],
        "candidates": [],
    }, ensure_ascii=False), encoding="utf-8")


class TimelineWordsTests(FixtureCase):
    def setUp(self):
        super().setUp()
        self._cache = tempfile.TemporaryDirectory()
        self.cache = Path(self._cache.name)

    def tearDown(self):
        self._cache.cleanup()
        super().tearDown()

    def test_words_are_mapped_to_timeline_axis(self):
        src = self.fixtures.video_av
        _write_transcript(src, self.cache, [
            {"word": "раз", "start": 0.2, "end": 0.9},
            {"word": "два", "start": 1.5, "end": 2.2},
        ])
        timeline = Timeline([
            TimelineItem(str(src), "video", 1.0, 3.0, True, "av", 3.0),  # слова 1.5..2.2 попадают
            TimelineItem(str(src), "video", 0.0, 1.0, True, "av", 3.0),  # слово 0.2..0.9 попадает
        ])
        words, missing = timeline_words(timeline, self.cache)
        self.assertEqual(missing, [])
        self.assertEqual([w["word"] for w in words], ["два", "раз"])
        self.assertAlmostEqual(words[0]["start"], 0.5, places=2)  # 1.5 - 1.0 с
        self.assertAlmostEqual(words[1]["start"], 2.0 + 0.2, places=2)  # начало второго фрагмента на шкале = 2.0

    def test_missing_transcript_is_reported(self):
        timeline = Timeline([TimelineItem(str(self.fixtures.video_silent), "video", 0.0, 2.0, False, "s", 2.0)])
        words, missing = timeline_words(timeline, self.cache)
        self.assertEqual(words, [])
        self.assertEqual(missing, [str(self.fixtures.video_silent)])

    @requires_ffmpeg
    def test_subtitled_render_keeps_duration_and_frame_size(self):
        src = self.fixtures.video_av
        out = Path(self._cache.name) / "sub.mp4"
        words = [{"word": "привет", "start": 0.3, "end": 1.0}, {"word": "мир", "start": 1.1, "end": 2.0}]
        render_subtitled(src, 3.0, words, out, aspect="9:16", subtitles=preset_style("classic"))
        info = probe(out, FFPROBE)
        self.assertAlmostEqual(info.duration, 3.0, delta=0.3)
        self.assertEqual((info.width, info.height), (1080, 1920))
        self.assertFalse(list(out.parent.glob("*.partial.mp4")))


if __name__ == "__main__":
    unittest.main()
