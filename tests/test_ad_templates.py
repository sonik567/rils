import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core.ad_templates import DEFAULT, NONE, AdTemplateError, AdTemplateStore
from ai_video_editor.core.overlay import Layer, OverlayTemplate
from ai_video_editor.storage.db import Database


class AdTemplateStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "ads.sqlite3")
        self.store = AdTemplateStore(self.db)
        self.brand = OverlayTemplate("Бренд", (Layer(kind="text", text="Скидка 10%", y=0.9),))

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_save_list_and_replace_by_name(self):
        self.store.save(self.brand)
        self.store.save(OverlayTemplate("Бренд", (Layer(kind="text", text="Новый текст"),)))
        items = self.store.list()
        self.assertEqual([t.name for t in items], ["Бренд"])
        self.assertEqual(items[0].layers[0].text, "Новый текст")

    def test_invalid_template_is_not_saved(self):
        with self.assertRaises(AdTemplateError):
            self.store.save(OverlayTemplate("Плохой", (Layer(kind="text", text=""),)))
        self.assertEqual(self.store.list(), [])

    def test_default_choice_and_resolution(self):
        self.store.save(self.brand)
        self.assertIsNone(self.store.resolve(NONE))
        self.assertIsNone(self.store.resolve(DEFAULT))  # по умолчанию ещё не задан
        self.store.set_default("Бренд")
        self.assertEqual(self.store.resolve(DEFAULT).name, "Бренд")
        self.assertEqual(self.store.resolve("Бренд").name, "Бренд")
        with self.assertRaises(AdTemplateError):
            self.store.resolve("Нет такого")

    def test_deleting_default_clears_it(self):
        self.store.save(self.brand)
        self.store.set_default("Бренд")
        self.store.delete("Бренд")
        self.assertEqual(self.store.default_name(), "")
        self.assertEqual(self.store.list(), [])

    def test_default_must_exist(self):
        with self.assertRaises(AdTemplateError):
            self.store.set_default("призрак")

    def test_choices_list_offers_none_default_and_each_template(self):
        self.store.save(self.brand)
        keys = [k for k, _ in self.store.choices()]
        self.assertEqual(keys, [NONE, DEFAULT, "Бренд"])

    def test_broken_stored_item_is_skipped(self):
        self.db.set_setting("ad_templates", [{"name": "битый", "layers": [{"kind": "text", "text": ""}]},
                                             self.brand.to_dict()])
        self.assertEqual([t.name for t in self.store.list()], ["Бренд"])


if __name__ == "__main__":
    unittest.main()
