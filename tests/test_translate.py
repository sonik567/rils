"""Перевод субтитров: тайминги сохраняются, переводчик подменяется в тестах."""
import unittest

from ai_video_editor.core.translate import (
    TARGET_LANGUAGES,
    ArgosTranslator,
    TranslateError,
    language_name,
    spread_words,
    translate_segments,
)


class FakeTranslator:
    """Переводит «по словарю» и запоминает, что его просили."""

    def __init__(self, table):
        self.table = table
        self.calls = []

    def translate(self, texts, source, target):
        self.calls.append((list(texts), source, target))
        return [" ".join(self.table.get(word, word) for word in text.split()) for text in texts]


class SpreadTests(unittest.TestCase):
    def test_words_share_the_segment_span(self):
        words = spread_words("один два три", 2.0, 5.0)
        self.assertEqual([w["word"] for w in words], ["один", "два", "три"])
        self.assertAlmostEqual(words[0]["start"], 2.0)
        self.assertAlmostEqual(words[-1]["end"], 5.0)
        self.assertTrue(all(w["end"] > w["start"] for w in words))

    def test_empty_text_or_zero_span_gives_no_words(self):
        self.assertEqual(spread_words("   ", 0.0, 1.0), [])
        self.assertEqual(spread_words("слово", 1.0, 1.0), [])


class TranslateSegmentsTests(unittest.TestCase):
    SEGMENTS = [
        {"start": 0.0, "end": 2.0, "text": "привет мир", "words": []},
        {"start": 2.5, "end": 4.0, "text": "", "words": []},
        {"start": 4.0, "end": 6.0, "text": "пока", "words": []},
    ]

    def test_timing_is_kept_and_text_is_translated(self):
        fake = FakeTranslator({"привет": "hello", "мир": "world", "пока": "bye"})
        result = translate_segments(self.SEGMENTS, fake, "ru", "en")
        self.assertEqual([(s["start"], s["end"]) for s in result], [(0.0, 2.0), (2.5, 4.0), (4.0, 6.0)])
        self.assertEqual(result[0]["text"], "hello world")
        self.assertEqual([w["word"] for w in result[0]["words"]], ["hello", "world"])
        self.assertEqual(result[1]["words"], [])
        self.assertEqual(fake.calls[0][1:], ("ru", "en"))

    def test_same_language_is_a_copy_without_translator(self):
        fake = FakeTranslator({})
        result = translate_segments(self.SEGMENTS, fake, "ru", "ru")
        self.assertEqual(result[0]["text"], "привет мир")
        self.assertEqual(fake.calls, [])

    def test_count_mismatch_is_refused(self):
        class Broken:
            def translate(self, texts, source, target):
                return []

        with self.assertRaises(TranslateError):
            translate_segments(self.SEGMENTS, Broken(), "ru", "en")


class ArgosTests(unittest.TestCase):
    def test_missing_package_gives_a_clear_message(self):
        try:
            import argostranslate  # noqa: F401
        except ImportError:
            with self.assertRaises(TranslateError) as ctx:
                ArgosTranslator()
            self.assertIn("argostranslate", str(ctx.exception))
        else:
            self.skipTest("argostranslate установлен: проверка пропущена")

    def test_language_list_and_names(self):
        codes = [code for code, _ in TARGET_LANGUAGES]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertEqual(language_name("ru"), "Русский")
        self.assertEqual(language_name("xx"), "xx")


if __name__ == "__main__":
    unittest.main()
