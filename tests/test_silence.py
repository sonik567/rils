import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.silence import (
    detect_silences,
    items_for_intervals,
    merge_intervals,
    parse_silences,
    speech_from_silences,
    speech_from_words,
)
from ai_video_editor.core.timeline import Timeline
from tests.support import FFMPEG, requires_ffmpeg


class SpeechIntervalTests(unittest.TestCase):
    def test_short_gaps_stay_inside_phrase(self):
        words = [{"start": 0.0, "end": 0.5}, {"start": 0.8, "end": 1.2}, {"start": 3.0, "end": 3.4}]
        spans = speech_from_words(words, min_gap=0.6, pad=0.1)
        self.assertEqual(len(spans), 2)
        self.assertAlmostEqual(spans[0][0], 0.0)
        self.assertAlmostEqual(spans[0][1], 1.3, places=2)  # фраза 0..1.2 плюс отступ

    def test_window_clips_intervals(self):
        words = [{"start": 0.0, "end": 1.0}, {"start": 5.0, "end": 6.0}]
        spans = speech_from_words(words, min_gap=0.6, pad=0.0, window=(4.0, 10.0))
        self.assertEqual(spans, [(5.0, 6.0)])

    def test_silencedetect_output_is_parsed_and_inverted(self):
        text = "[silencedetect @ 0x1] silence_start: 1.5\n[silencedetect @ 0x1] silence_end: 3.0 | silence_duration: 1.5\n"
        silences = parse_silences(text)
        self.assertEqual(silences, [(1.5, 3.0)])
        speech = speech_from_silences(silences, duration=5.0, pad=0.0)
        self.assertEqual(speech, [(0.0, 1.5), (3.0, 5.0)])

    def test_merge_intervals(self):
        self.assertEqual(merge_intervals([(0, 1), (0.5, 2), (3, 4)]), [(0, 2), (3, 4)])
        self.assertEqual(merge_intervals([(0, 1), (1.2, 2)], join_gap=0.1), [(0, 1), (1.2, 2)])
        self.assertEqual(merge_intervals([(0, 1), (1.2, 2)], join_gap=0.3), [(0, 2)])

    def test_items_respect_minimum_length(self):
        items = items_for_intervals("/a.mp4", "video", [(0, 0.05), (1, 3)], has_audio=True, name="a",
                                    source_duration=10)
        self.assertEqual([(i.start, i.end) for i in items], [(1, 3)])


def _write_wav(path: Path, parts: list[tuple[float, bool]], rate: int = 48000) -> None:
    """Пишет WAV: участки с тоном (True) и тишиной (False)."""
    import math
    import struct
    import wave

    frames = bytearray()
    t = 0
    for duration, tone in parts:
        for _ in range(int(duration * rate)):
            value = int(12000 * math.sin(2 * math.pi * 440 * t / rate)) if tone else 0
            frames += struct.pack("<h", value)
            t += 1
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(bytes(frames))


@requires_ffmpeg
class SilenceDetectionTests(unittest.TestCase):
    def test_real_audio_with_gap_is_detected_and_cut(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gap.wav"
            # 1 с тона, 2 с тишины, 1 с тона
            _write_wav(path, [(1.0, True), (2.0, False), (1.0, True)])
            silences = detect_silences(FFMPEG, path, noise_db=-35, min_silence=0.6)
            self.assertEqual(len(silences), 1)
            s, e = silences[0]
            self.assertAlmostEqual(s, 1.0, delta=0.15)
            self.assertAlmostEqual(e, 3.0, delta=0.15)
            speech = speech_from_silences(silences, duration=4.0, pad=0.05)
            self.assertEqual(len(speech), 2)
            timeline = Timeline()
            for item in items_for_intervals(str(path), "video", speech, has_audio=True, name="gap",
                                            source_duration=4.0):
                timeline.add(item)
            self.assertAlmostEqual(timeline.duration, 2.1, delta=0.25)  # две речевые части по ~1 с с отступами


if __name__ == "__main__":
    unittest.main()
