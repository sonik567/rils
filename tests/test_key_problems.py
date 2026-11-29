"""Диагностика ключей приложения: что именно не найдено и где это взять."""
import json
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.publish import KEY_NAMES, key_problems


class KeyProblemsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "oauth.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, data) -> None:
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_missing_file_reports_every_platform(self):
        problems = key_problems(self.path)
        self.assertEqual(set(problems), set(KEY_NAMES))
        for platform, problem in problems.items():
            self.assertFalse(problem.file_exists)
            message = problem.message()
            self.assertIn("файла нет", message)
            self.assertIn("docs/OAUTH_SETUP.md", message)

    def test_complete_file_has_no_problems(self):
        self._write({"youtube": {"client_id": "a", "client_secret": "b"},
                     "tiktok": {"client_key": "c", "client_secret": "d"}})
        self.assertEqual(key_problems(self.path), {})

    def test_missing_secret_names_the_exact_key_and_platform(self):
        self._write({"youtube": {"client_id": "a"}, "tiktok": {"client_key": "c", "client_secret": "d"}})
        problems = key_problems(self.path)
        self.assertEqual(list(problems), ["youtube"])
        self.assertEqual(problems["youtube"].missing, ("client_secret",))
        message = problems["youtube"].message()
        self.assertIn("«youtube.client_secret»", message)
        self.assertIn("YouTube Shorts", message)
        self.assertIn("Google Cloud", message)
        self.assertNotIn("client_id", message)

    def test_blank_values_count_as_missing(self):
        self._write({"tiktok": {"client_key": "   ", "client_secret": ""}})
        problems = key_problems(self.path)
        self.assertEqual(problems["tiktok"].missing, ("client_key", "client_secret"))
        self.assertIn("TikTok", problems["tiktok"].message())

    def test_no_block_for_platform_reports_both_keys(self):
        self._write({"youtube": {"client_id": "a", "client_secret": "b"}})
        problems = key_problems(self.path)
        self.assertEqual(problems["tiktok"].missing, KEY_NAMES["tiktok"])

    def test_broken_json_is_treated_as_missing_keys_not_crash(self):
        self.path.write_text("{не json", encoding="utf-8")
        problems = key_problems(self.path)
        self.assertEqual(set(problems), set(KEY_NAMES))
        self.assertTrue(all(p.file_exists for p in problems.values()))

    def test_non_object_root_is_handled(self):
        self._write(["не", "объект"])
        self.assertEqual(set(key_problems(self.path)), set(KEY_NAMES))

    def test_message_tells_where_to_enter_keys_and_how_to_check(self):
        self._write({})
        message = key_problems(self.path)["youtube"].message()
        self.assertIn(str(self.path), message)
        self.assertIn("Проверить ключи", message)


if __name__ == "__main__":
    unittest.main()
