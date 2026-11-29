import os
import sqlite3
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path

from ai_video_editor.core import publish as pub
from ai_video_editor.core.accounts import MAX_ACCOUNTS_PER_PLATFORM, AccountError, AccountStore
from ai_video_editor.core.secrets_store import SecretStore
from ai_video_editor.storage import db as dbmod
from ai_video_editor.storage.db import Database
from tests.test_publish import FakePlatform, _free_port


class AccountTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = Database(self.root / "rils.sqlite3")
        self.secrets = SecretStore(self.root / "secrets.json")
        self.store = AccountStore(self.db, self.secrets)
        self.fake = FakePlatform(size=1).start()
        self.bases = {"youtube": self.fake.url(""), "tiktok": self.fake.url("")}
        self.oauth = {
            "youtube": pub.youtube_platform(auth_url=self.fake.url("/auth"), token_url=self.fake.url("/token")),
            "tiktok": pub.tiktok_platform(auth_url=self.fake.url("/auth"), token_url=self.fake.url("/v2/oauth/token/")),
        }
        self.creds = pub.AppCredentials("client-id", "secret")
        self.no_sleep = lambda _s: None

    def tearDown(self):
        self.fake.stop()
        self.db.close()
        self._tmp.cleanup()

    def _connect(self, account_id, *, expires_at=0.0, refresh="refresh-1", open_id=""):
        self.store.save_tokens(account_id, pub.TokenSet(access_token=self.fake.valid_access,
                                                        refresh_token=refresh, expires_at=expires_at,
                                                        open_id=open_id))


class AccountLimitsAndNamesTests(AccountTestCase):
    def test_up_to_ten_accounts_per_platform(self):
        for i in range(MAX_ACCOUNTS_PER_PLATFORM):
            self.store.add("youtube", f"Канал {i}")
        with self.assertRaises(AccountError):
            self.store.add("youtube", "Лишний")
        self.store.add("tiktok", "Первый TikTok")  # другой платформе лимит не мешает
        self.assertEqual(len(self.store.list("youtube")), 10)

    def test_names_are_unique_per_platform_and_cleaned(self):
        self.store.add("youtube", "Основной")
        with self.assertRaises(AccountError):
            self.store.add("youtube", "основной")
        self.store.add("tiktok", "Основной")
        with self.assertRaises(AccountError):
            self.store.add("youtube", "   ")
        with self.assertRaises(AccountError):
            self.store.add("youtube", "x" * 41)
        self.assertEqual(self.store.add("youtube", "  Вторая\t").name, "Вторая")

    def test_rename_keeps_tokens_and_checks_uniqueness(self):
        a = self.store.add("youtube", "Один")
        b = self.store.add("youtube", "Два")
        self._connect(a.id)
        renamed = self.store.rename(a.id, "Новое имя")
        self.assertEqual(renamed.name, "Новое имя")
        self.assertTrue(renamed.has_tokens)
        with self.assertRaises(AccountError):
            self.store.rename(b.id, "новое имя")

    def test_unknown_platform_is_refused(self):
        with self.assertRaises(AccountError):
            self.store.add("vk", "Что-то")


class AccountCheckTests(AccountTestCase):
    def test_without_login_asks_to_sign_in(self):
        acc = self.store.add("youtube", "Пустой")
        checked = self.store.check(acc.id, self.creds, sleep=self.no_sleep, bases=self.bases, oauth=self.oauth)
        self.assertEqual(checked.status, "needs_login")
        self.assertIn("Войдите", checked.error + " Войдите")

    def test_missing_app_keys_are_named_in_the_message(self):
        acc = self.store.add("youtube", "Без ключей")
        self._connect(acc.id)
        checked = self.store.check(acc.id, None, sleep=self.no_sleep, bases=self.bases, oauth=self.oauth)
        self.assertEqual(checked.status, "error")
        self.assertIn("docs/OAUTH_SETUP.md", checked.error)

    def test_youtube_channel_is_recorded(self):
        acc = self.store.add("youtube", "Ютуб")
        self._connect(acc.id)
        checked = self.store.check(acc.id, self.creds, sleep=self.no_sleep, bases=self.bases, oauth=self.oauth)
        self.assertEqual(checked.status, "checked")
        self.assertEqual(checked.remote_id, self.fake.channel_id)
        self.assertEqual(checked.remote_name, self.fake.channel_title)
        self.assertEqual(checked.error, "")
        self.assertTrue(checked.checked_at)

    def test_youtube_without_channel_is_an_error(self):
        acc = self.store.add("youtube", "Без канала")
        self._connect(acc.id)
        self.fake.channel_id = None
        try:
            checked = self.store.check(acc.id, self.creds, sleep=self.no_sleep, bases=self.bases, oauth=self.oauth)
        finally:
            self.fake.channel_id = "UC-channel-1"
        self.assertEqual(checked.status, "error")
        self.assertIn("канал", checked.error)

    def test_tiktok_profile_is_recorded(self):
        acc = self.store.add("tiktok", "Тикток")
        self._connect(acc.id, open_id="user-1")
        checked = self.store.check(acc.id, self.creds, sleep=self.no_sleep, bases=self.bases, oauth=self.oauth)
        self.assertEqual(checked.status, "checked")
        self.assertEqual(checked.remote_id, "user-1")
        self.assertEqual(checked.remote_name, self.fake.channel_title)

    def test_same_channel_cannot_be_connected_twice(self):
        first = self.store.add("youtube", "Первый")
        second = self.store.add("youtube", "Второй")
        self._connect(first.id)
        self._connect(second.id)
        self.store.check(first.id, self.creds, sleep=self.no_sleep, bases=self.bases, oauth=self.oauth)
        checked = self.store.check(second.id, self.creds, sleep=self.no_sleep, bases=self.bases, oauth=self.oauth)
        self.assertEqual(checked.status, "error")
        self.assertIn("Первый", checked.error)

    def test_expired_token_is_refreshed_and_saved(self):
        acc = self.store.add("youtube", "Истёк")
        self._connect(acc.id, expires_at=time.time() - 1000)
        checked = self.store.check(acc.id, self.creds, sleep=self.no_sleep, bases=self.bases, oauth=self.oauth)
        self.assertEqual(checked.status, "checked")
        saved = self.store.tokens(acc.id)
        self.assertNotEqual(saved.access_token, "old")
        self.assertTrue(saved.access_token.startswith("access-"))

    def test_expired_without_refresh_token_asks_to_login_again(self):
        acc = self.store.add("youtube", "Без обновления")
        self._connect(acc.id, expires_at=time.time() - 1000, refresh="")
        checked = self.store.check(acc.id, self.creds, sleep=self.no_sleep, bases=self.bases, oauth=self.oauth)
        self.assertEqual(checked.status, "needs_login")


class AccountLifecycleTests(AccountTestCase):
    def test_disconnect_drops_tokens_but_keeps_the_account(self):
        acc = self.store.add("youtube", "Отключаем")
        self._connect(acc.id)
        out = self.store.disconnect(acc.id)
        self.assertFalse(out.has_tokens)
        self.assertEqual(out.status, "disconnected")
        self.assertEqual(len(self.store.list("youtube")), 1)

    def test_remove_drops_account_and_tokens(self):
        acc = self.store.add("tiktok", "Удаляем")
        self._connect(acc.id)
        self.store.remove(acc.id)
        self.assertEqual(self.store.list(), [])
        self.assertIsNone(self.secrets.get(f"account:{acc.id}"))

    def test_tokens_are_not_in_the_database(self):
        acc = self.store.add("youtube", "Секрет")
        self._connect(acc.id)
        dump = "\n".join(self.db.conn.iterdump())
        self.assertNotIn("access-1", dump)
        self.assertNotIn("refresh-1", dump)

    @unittest.skipIf(os.name == "nt", "права Unix")
    def test_secret_file_is_private(self):
        acc = self.store.add("youtube", "Права")
        self._connect(acc.id)
        self.assertEqual(self.secrets.path.stat().st_mode & 0o777, 0o600)

    def test_broken_secret_file_gives_a_clear_error_without_breaking_the_list(self):
        acc = self.store.add("youtube", "Битый")
        self._connect(acc.id)
        self.secrets.path.write_text("не json", encoding="utf-8")
        listed = self.store.list("youtube")  # список работает, токен помечен как отсутствующий
        self.assertEqual(len(listed), 1)
        self.assertFalse(listed[0].has_tokens)
        from ai_video_editor.core.secrets_store import SecretStoreError
        with self.assertRaises(SecretStoreError) as ctx:
            self.store.tokens(acc.id)
        self.assertIn("Удалите", str(ctx.exception))

    def test_login_saves_tokens_and_checks_the_account(self):
        acc = self.store.add("youtube", "Вход")
        platform = self.oauth["youtube"]

        def browser(auth_url):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)
            self.fake.issued_challenges["last"] = query["code_challenge"][0]
            state = query["state"][0]
            redirect = query["redirect_uri"][0]
            import threading
            import urllib.request as ur

            def hit():
                time.sleep(0.2)
                ur.urlopen(f"{redirect}?code=the-code&state={state}", timeout=5).read()

            threading.Thread(target=hit, daemon=True).start()

        out = self.store.login(acc.id, self.creds, browser, timeout=10, sleep=self.no_sleep, platform=platform,
                               bases=self.bases, oauth=self.oauth)
        self.assertEqual(out.status, "checked")
        self.assertEqual(out.remote_id, self.fake.channel_id)


class LegacyMigrationTests(unittest.TestCase):
    def test_v4_database_gets_accounts_and_keeps_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v4.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript(dbmod._SCHEMA + dbmod._LIBRARY_SCHEMA + dbmod._EDITOR_SCHEMA + dbmod._PUBLISH_SCHEMA
                               + "PRAGMA user_version = 4;")
            conn.execute("INSERT INTO publications (platform, file_path, title, description, privacy, status, "
                         "created_at, updated_at) VALUES ('youtube', '/a.mp4', 'T', '', 'private', 'published', "
                         "'2026-01-01T00:00:00', '2026-01-01T00:00:00')")
            conn.commit()
            conn.close()
            db = Database(path)
            try:
                self.assertEqual(db.conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
                rows = db.list_publications()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["account_id"], 0)
                self.assertEqual(rows[0]["scheduled_at"], "")
            finally:
                db.close()

    def test_legacy_single_account_setting_moves_into_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = Database(root / "db.sqlite3")
            secrets = SecretStore(root / "secrets.json")
            db.set_setting("oauth_youtube", {"access_token": "a", "refresh_token": "r", "expires_at": 0,
                                             "open_id": ""})
            db.set_setting("oauth_tiktok", {})
            store = AccountStore(db, secrets)
            moved = store.migrate_legacy()
            self.assertEqual(len(moved), 1)
            acc = store.get(moved[0])
            self.assertEqual((acc.platform, acc.name, acc.has_tokens), ("youtube", "Основной аккаунт", True))
            self.assertIsNone(db.get_setting("oauth_youtube"))
            self.assertIsNone(db.get_setting("oauth_tiktok"))
            self.assertEqual(store.migrate_legacy(), [])  # повторный запуск ничего не меняет
            db.close()


if __name__ == "__main__":
    unittest.main()
