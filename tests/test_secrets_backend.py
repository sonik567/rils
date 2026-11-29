"""Токены: системное хранилище и резервный файл. Системные API подменяются (на Linux их нет)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

from ai_video_editor.core import system_keychain as sk
from ai_video_editor.core.secrets_store import SecretStore


class FakeKeychain(sk.SystemKeychain):
    title = "тестовое хранилище"

    def __init__(self, broken: bool = False) -> None:
        self.items: dict[str, str] = {}
        self.broken = broken

    def get(self, name):
        if self.broken:
            raise sk.KeychainError("недоступно")
        return self.items.get(name)

    def set(self, name, text):
        if self.broken:
            raise sk.KeychainError("недоступно")
        self.items[name] = text

    def delete(self, name):
        if self.broken:
            raise sk.KeychainError("недоступно")
        self.items.pop(name, None)


class SecretsBackendTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "secrets.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_tokens_go_to_keychain_not_to_file(self):
        kc = FakeKeychain()
        store = SecretStore(self.path, keychain=kc)
        store.set("account:1", {"access_token": "abc"})
        self.assertEqual(store.get("account:1"), {"access_token": "abc"})
        self.assertIn("tokens:account:1", kc.items)
        self.assertFalse(self.path.exists())

    def test_file_is_used_when_keychain_breaks(self):
        store = SecretStore(self.path, keychain=FakeKeychain(broken=True))
        store.set("account:2", {"refresh_token": "r"})
        self.assertEqual(store.get("account:2"), {"refresh_token": "r"})
        self.assertTrue(self.path.exists())

    def test_legacy_file_value_is_still_read(self):
        self.path.write_text(json.dumps({"account:3": {"access_token": "old"}}), encoding="utf-8")
        store = SecretStore(self.path, keychain=FakeKeychain())
        self.assertEqual(store.get("account:3"), {"access_token": "old"})

    def test_moving_to_keychain_removes_file_copy(self):
        self.path.write_text(json.dumps({"account:4": {"access_token": "old"}}), encoding="utf-8")
        kc = FakeKeychain()
        store = SecretStore(self.path, keychain=kc)
        store.set("account:4", {"access_token": "new"})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {})
        self.assertEqual(store.get("account:4"), {"access_token": "new"})

    def test_delete_clears_both_places(self):
        kc = FakeKeychain()
        store = SecretStore(self.path, keychain=kc)
        store.set("account:5", {"access_token": "x"})
        self.path.write_text(json.dumps({"account:5": {"access_token": "y"}}), encoding="utf-8")
        store.delete("account:5")
        self.assertIsNone(store.get("account:5"))
        self.assertNotIn("tokens:account:5", kc.items)

    def test_corrupt_keychain_value_is_reported(self):
        kc = FakeKeychain()
        kc.items["tokens:account:6"] = "{не json"
        store = SecretStore(self.path, keychain=kc)
        from ai_video_editor.core.secrets_store import SecretStoreError
        with self.assertRaises(SecretStoreError):
            store.get("account:6")

    def test_backend_title_tells_where_tokens_are(self):
        self.assertIn("резервный", SecretStore(self.path).backend_title)
        self.assertEqual(SecretStore(self.path, keychain=FakeKeychain()).backend_title, "тестовое хранилище")

    def test_env_switch_disables_system_keychain(self):
        import os
        old = os.environ.get("RILS_NO_KEYCHAIN")
        os.environ["RILS_NO_KEYCHAIN"] = "1"
        try:
            self.assertIsNone(sk.default_keychain())
        finally:
            if old is None:
                os.environ.pop("RILS_NO_KEYCHAIN", None)
            else:
                os.environ["RILS_NO_KEYCHAIN"] = old

    @unittest.skipIf(sys.platform in ("darwin", "win32"), "проверка для Linux")
    def test_linux_has_no_system_keychain_and_falls_back_to_file(self):
        self.assertIsNone(sk.default_keychain())
        store = SecretStore(self.path, keychain=sk.default_keychain())
        store.set("account:7", {"access_token": "z"})
        self.assertEqual(store.get("account:7"), {"access_token": "z"})


if __name__ == "__main__":
    unittest.main()
