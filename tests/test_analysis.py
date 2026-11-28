"""Этап 2: оркестратор анализа. Движок (Whisper, OpenCV) заменяется заглушками.

Настоящее распознавание речи и поиск моментов здесь не запускаются: в среде
разработки нет faster-whisper и numpy. Проверяется логика: параметры, кэш
транскрипта, отмена, разбор результатов, папки на каждый файл.
"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

# Движок читает папку данных при импорте, поэтому задаём её до первого импорта.
_TMP = tempfile.mkdtemp(prefix="aive-engine-")
os.environ["VIRALCUT_DATA"] = str(Path(_TMP) / "engine-data")

from ai_video_editor.core.analysis import (  # noqa: E402
    AnalysisCancelled,
    AnalysisParams,
    _to_candidate,
    analyze_media,
)
from tests.support import FFMPEG, FFPROBE, FixtureCase, requires_ffmpeg  # noqa: E402

FAKE_SEGMENTS = [{"start": 0.0, "end": 2.0, "text": "привет", "words": []}]
FAKE_FOUND = [
    {"start": 5.0, "end": 30.0, "duration": 25.0, "score": 7.5, "title": "Лучший", "hook": "Смотри",
     "text": "текст", "parts": [{"start": 5.0, "end": 30.0}], "caption": "", "keywords": []},
    {"start": 40.0, "end": 60.0, "duration": 20.0, "score": 9.1, "title": "Топ", "hook": "",
     "text": "ещё", "parts": []},
]


class ParamsTests(unittest.TestCase):
    def test_valid_defaults(self):
        AnalysisParams().validate()

    def test_rejects_zero_count(self):
        with self.assertRaises(ValueError):
            AnalysisParams(count=0).validate()

    def test_rejects_target_outside_range(self):
        with self.assertRaises(ValueError):
            AnalysisParams(min_dur=20, max_dur=30, target_dur=45).validate()

    def test_rejects_inverted_range(self):
        with self.assertRaises(ValueError):
            AnalysisParams(min_dur=60, max_dur=15, target_dur=30).validate()


class CandidateParsingTests(unittest.TestCase):
    def test_fields_and_defaults(self):
        cand = _to_candidate({"start": 1, "end": 11, "score": 3})
        self.assertEqual((cand.start, cand.end, cand.score), (1.0, 11.0, 3.0))
        self.assertEqual(cand.title, "Без названия")
        self.assertEqual(cand.duration, 10.0)
        self.assertEqual(cand.parts, ())

    def test_parts_are_spans(self):
        cand = _to_candidate(FAKE_FOUND[0])
        self.assertEqual(len(cand.parts), 1)
        self.assertEqual((cand.parts[0].start, cand.parts[0].end), (5.0, 30.0))


@requires_ffmpeg
class AnalyzeMediaTests(FixtureCase):
    def setUp(self):
        self._work = tempfile.TemporaryDirectory()
        self.cache = Path(self._work.name) / "cache"

    def tearDown(self):
        self._work.cleanup()

    def _run(self, transcribe_mock, find_mock, **kwargs):
        with mock.patch("ai_video_editor.engine.transcribe.transcribe", transcribe_mock), \
             mock.patch("ai_video_editor.engine.analyze.find_segments", find_mock):
            return analyze_media(self.fixtures.video_av, self.cache, AnalysisParams(), **kwargs)

    def test_results_sorted_by_score_descending(self):
        transcribe = mock.Mock(return_value={"language": "ru", "segments": FAKE_SEGMENTS})
        find = mock.Mock(return_value=FAKE_FOUND)
        candidates, language = self._run(transcribe, find)
        self.assertEqual([c.title for c in candidates], ["Топ", "Лучший"])
        self.assertEqual(language, "ru")

    def test_moments_are_saved_with_transcript_and_reloaded(self):
        from ai_video_editor.core.analysis import load_analysis

        transcribe = mock.Mock(return_value={"language": "ru", "segments": FAKE_SEGMENTS})
        self._run(transcribe, mock.Mock(return_value=FAKE_FOUND))
        saved = load_analysis(self.fixtures.video_av, self.cache)
        self.assertTrue(saved["analyzed"])
        self.assertEqual([c.title for c in saved["candidates"]], ["Топ", "Лучший"])
        self.assertEqual(saved["candidates"][1].parts[0].start, 5.0)
        self.assertEqual(saved["segments"], FAKE_SEGMENTS)

    def test_new_analysis_replaces_moments_without_duplicates(self):
        from ai_video_editor.core.analysis import load_analysis

        transcribe = mock.Mock(return_value={"language": "ru", "segments": FAKE_SEGMENTS})
        self._run(transcribe, mock.Mock(return_value=FAKE_FOUND))
        self._run(transcribe, mock.Mock(return_value=FAKE_FOUND[:1]))
        saved = load_analysis(self.fixtures.video_av, self.cache)
        self.assertEqual([c.title for c in saved["candidates"]], ["Лучший"])

    def test_old_transcript_without_moments_is_marked_unanalyzed(self):
        from ai_video_editor.core.analysis import load_analysis, transcript_file

        transcribe = mock.Mock(return_value={"language": "ru", "segments": FAKE_SEGMENTS})
        self._run(transcribe, mock.Mock(return_value=FAKE_FOUND))
        path = transcript_file(self.fixtures.video_av, self.cache)
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("candidates")
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        saved = load_analysis(self.fixtures.video_av, self.cache)
        self.assertFalse(saved["analyzed"])
        self.assertEqual(saved["candidates"], [])
        self.assertEqual(saved["segments"], FAKE_SEGMENTS)

    def test_transcript_is_cached_and_reused(self):
        transcribe = mock.Mock(return_value={"language": "ru", "segments": FAKE_SEGMENTS})
        find = mock.Mock(return_value=FAKE_FOUND)
        self._run(transcribe, find)
        self.assertEqual(transcribe.call_count, 1)

        transcribe_again = mock.Mock(side_effect=AssertionError("не должно распознавать повторно"))
        candidates, _ = self._run(transcribe_again, find)
        self.assertEqual(len(candidates), 2)
        self.assertEqual(find.call_count, 2)

    def test_each_media_gets_its_own_workdir(self):
        transcribe = mock.Mock(return_value={"language": "ru", "segments": FAKE_SEGMENTS})
        find = mock.Mock(return_value=[])
        self._run(transcribe, find)
        passed_workdir = transcribe.call_args.args[1]
        self.assertNotEqual(passed_workdir, self.cache)
        self.assertEqual(passed_workdir.parent, self.cache)

    def test_cancel_before_start_raises_and_skips_engine(self):
        transcribe = mock.Mock()
        find = mock.Mock()
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(AnalysisCancelled):
            self._run(transcribe, find, cancel=cancel)
        transcribe.assert_not_called()
        find.assert_not_called()

    def test_progress_reaches_completion(self):
        transcribe = mock.Mock(return_value={"language": "ru", "segments": FAKE_SEGMENTS})
        find = mock.Mock(return_value=[])
        seen: list[float] = []
        self._run(transcribe, find, on_progress=lambda f, _t: seen.append(f))
        self.assertEqual(seen[-1], 1.0)
        self.assertEqual(seen, sorted(seen))

    def test_corrupt_transcript_cache_is_rebuilt(self):
        transcribe = mock.Mock(return_value={"language": "ru", "segments": FAKE_SEGMENTS})
        find = mock.Mock(return_value=[])
        self._run(transcribe, find)
        cached = next(self.cache.rglob("transcript.json"))
        cached.write_text("{broken", encoding="utf-8")
        self._run(transcribe, find)
        self.assertEqual(transcribe.call_count, 2)
        json.loads(cached.read_text(encoding="utf-8"))  # файл снова корректный


if __name__ == "__main__":
    unittest.main()
