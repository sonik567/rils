import base64
import hashlib
import json
import sqlite3
import socket
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ai_video_editor.core import publish as pub
from ai_video_editor.storage.db import Database
from ai_video_editor.storage import db as dbmod


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakePlatform:
    """Имитирует endpoints Google/YouTube и TikTok. Сценарии задаются через flags."""

    def __init__(self, size: int):
        self.size = size
        self.received = bytearray()
        self.calls: list[str] = []
        self.token_calls = 0
        self.valid_access = "access-1"
        self.issued_challenges: dict[str, str] = {}
        self.status_429_once = False
        self.tiktok_fail = False
        self.tiktok_poll = 0
        self.youtube_session = "/session/abc"
        self.upload_path = "/upload/tt"
        self.received_by_tiktok = bytearray()
        self.channel_id = "UC-channel-1"
        self.channel_title = "Канал тестера"
        self.open_id = "user-1"
        self.server = None
        self.port = 0

    def start(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                return

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _reply(self, code, payload=None, headers=None):
                data = json.dumps(payload or {}).encode() if payload is not None else b""
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _auth_ok(self):
                return self.headers.get("Authorization") == f"Bearer {outer.valid_access}"

            def do_POST(self):  # noqa: N802
                body = self._body()
                path = urllib.parse.urlparse(self.path).path
                outer.calls.append(f"POST {path}")
                if path in ("/token", "/v2/oauth/token/"):
                    outer.token_calls += 1
                    form = urllib.parse.parse_qs(body.decode())
                    if form.get("grant_type", [""])[0] == "authorization_code":
                        verifier = form["code_verifier"][0]
                        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
                        if expected != outer.issued_challenges.get("last"):
                            return self._reply(400, {"error": "invalid_grant", "error_description": "pkce"})
                    access = f"access-{outer.token_calls + 1}"
                    outer.valid_access = access
                    return self._reply(200, {"access_token": access, "refresh_token": "refresh-1",
                                             "expires_in": 3600, "open_id": "user-1"})
                if not self._auth_ok():
                    return self._reply(401, {"error": {"message": "unauthorized"}})
                if path == "/upload/youtube/v3/videos":
                    return self._reply(200, {}, {"Location": f"http://127.0.0.1:{outer.port}{outer.youtube_session}"})
                if path == "/v2/post/publish/video/init/":
                    data = json.loads(body)
                    outer.init_payload = data
                    return self._reply(200, {"data": {"publish_id": "pub-1",
                                                      "upload_url": f"http://127.0.0.1:{outer.port}{outer.upload_path}"},
                                             "error": {"code": "ok"}})
                if path == "/v2/post/publish/status/fetch/":
                    outer.tiktok_poll += 1
                    if outer.tiktok_fail:
                        return self._reply(200, {"data": {"status": "FAILED", "fail_reason": "unaudited_client"}})
                    state = "PROCESSING_UPLOAD" if outer.tiktok_poll < 2 else "PUBLISH_COMPLETE"
                    return self._reply(200, {"data": {"status": state}})
                self._reply(404, {"error": {"message": "нет такого адреса"}})

            def do_GET(self):  # noqa: N802
                path = urllib.parse.urlparse(self.path).path
                outer.calls.append(f"GET {path}")
                if not self._auth_ok():
                    return self._reply(401, {"error": {"message": "unauthorized"}})
                if path == "/youtube/v3/channels":
                    if outer.channel_id is None:
                        return self._reply(200, {"items": []})
                    return self._reply(200, {"items": [{"id": outer.channel_id,
                                                        "snippet": {"title": outer.channel_title}}]})
                if path == "/v2/user/info/":
                    return self._reply(200, {"data": {"user": {"open_id": outer.open_id,
                                                               "display_name": outer.channel_title}},
                                             "error": {"code": "ok", "message": ""}})
                if path == "/youtube/v3/videos":
                    if outer.status_429_once:
                        outer.status_429_once = False
                        return self._reply(429, {"error": {"message": "quota"}})
                    return self._reply(200, {"items": [{"status": {"uploadStatus": "processed"}}]})
                self._reply(404, {})

            def do_PUT(self):  # noqa: N802
                chunk = self._body()
                cr = self.headers.get("Content-Range", "")
                first_last, total = cr.replace("bytes ", "").split("/")
                first, last = (int(x) for x in first_last.split("-"))
                if self.path == outer.youtube_session:
                    if first != len(outer.received):
                        return self._reply(400, {"error": {"message": "неверный диапазон"}})
                    outer.received.extend(chunk)
                    if len(outer.received) < outer.size:
                        return self._reply(308, None, {"Range": f"bytes=0-{len(outer.received) - 1}"})
                    return self._reply(200, {"id": "vid123"})
                if self.path == outer.upload_path:
                    outer.received_by_tiktok.extend(chunk)
                    if len(outer.received_by_tiktok) < outer.size:
                        return self._reply(206, {})
                    return self._reply(201, {})
                self._reply(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"


class PublishTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.video = Path(self._tmp.name) / "short.mp4"
        self.data = bytes((i * 37) % 256 for i in range(3 * 1024 * 1024 + 123))
        self.video.write_bytes(self.data)
        self.fake = FakePlatform(len(self.data)).start()
        self._old_chunk = pub.CHUNK_SIZE
        pub.CHUNK_SIZE = 512 * 1024  # несколько частей на маленьком файле
        self.no_sleep = lambda _s: None
        self.creds = pub.AppCredentials("client-id", "secret")

    def tearDown(self):
        pub.CHUNK_SIZE = self._old_chunk
        self.fake.stop()
        self._tmp.cleanup()

    def test_pkce_pair_matches_s256(self):
        verifier, challenge = pub.make_pkce()
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(challenge, expected)
        self.assertGreaterEqual(len(verifier), 43)

    def test_authorize_url_contains_pkce_and_scopes(self):
        url = pub.authorize_url(pub.youtube_platform(), self.creds, "st", "ch", pub.REDIRECT_URI)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertIn("youtube.upload", query["scope"][0])
        tiktok = pub.authorize_url(pub.tiktok_platform(), self.creds, "st", "ch", pub.REDIRECT_URI)
        self.assertIn("client_key=client-id", tiktok)
        self.assertIn("video.publish", tiktok)

    def test_login_flow_exchanges_code_with_verifier(self):
        platform = pub.youtube_platform(auth_url=self.fake.url("/auth"), token_url=self.fake.url("/token"))
        port = _free_port()

        def browser(auth_url):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)
            self.fake.issued_challenges["last"] = query["code_challenge"][0]
            state = query["state"][0]
            redirect = query["redirect_uri"][0]

            def hit():
                time.sleep(0.2)
                urllib.request.urlopen(f"{redirect}?code=the-code&state={state}", timeout=5).read()

            threading.Thread(target=hit, daemon=True).start()

        tokens = pub.login(platform, self.creds, browser, timeout=10, port=port)
        self.assertEqual(tokens.refresh_token, "refresh-1")
        self.assertTrue(tokens.access_token.startswith("access-"))

    def test_login_rejects_wrong_state(self):
        platform = pub.youtube_platform(auth_url=self.fake.url("/auth"), token_url=self.fake.url("/token"))
        port = _free_port()

        def browser(auth_url):
            redirect = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)["redirect_uri"][0]
            threading.Thread(target=lambda: (time.sleep(0.2),
                                             urllib.request.urlopen(f"{redirect}?code=c&state=wrong", timeout=5).read()),
                             daemon=True).start()

        with self.assertRaises(pub.PublishError):
            pub.login(platform, self.creds, browser, timeout=10, port=port)

    def test_youtube_resumable_upload_completes_and_bytes_match(self):
        tokens = pub.TokenSet(access_token="access-1", refresh_token="r", expires_at=time.time() + 3600)
        uploader = pub.YouTubeUploader(tokens, base=self.fake.url(""), sleep=self.no_sleep)
        progress = []
        video_id = uploader.upload(self.video, "Тест", "описание", "unlisted", progress=progress.append)
        self.assertEqual(video_id, "vid123")
        self.assertEqual(bytes(self.fake.received), self.data)
        self.assertEqual(progress[-1], 1.0)

    def test_youtube_status_retries_on_429(self):
        tokens = pub.TokenSet(access_token="access-1", refresh_token="r", expires_at=time.time() + 3600)
        uploader = pub.YouTubeUploader(tokens, base=self.fake.url(""), sleep=self.no_sleep)
        self.fake.status_429_once = True
        self.assertEqual(uploader.status("vid123"), "processed")

    def test_expired_token_is_refreshed_before_request(self):
        tokens = pub.TokenSet(access_token="old", refresh_token="refresh-1", expires_at=time.time() - 10)
        platform = pub.youtube_platform(auth_url=self.fake.url("/auth"), token_url=self.fake.url("/token"))
        uploader = pub.YouTubeUploader(tokens, self.creds, base=self.fake.url(""), platform=platform,
                                       sleep=self.no_sleep)
        self.assertEqual(uploader.status("vid123"), "processed")
        self.assertGreaterEqual(self.fake.token_calls, 1)

    def test_tiktok_init_upload_and_wait_until_complete(self):
        tokens = pub.TokenSet(access_token="access-1", refresh_token="r", expires_at=time.time() + 3600)
        platform = pub.tiktok_platform(auth_url=self.fake.url("/auth"), token_url=self.fake.url("/v2/oauth/token/"))
        uploader = pub.TikTokUploader(tokens, self.creds, base=self.fake.url(""), platform=platform,
                                      sleep=self.no_sleep)
        publish_id = uploader.upload(self.video, "Тест TikTok", privacy="SELF_ONLY")
        self.assertEqual(publish_id, "pub-1")
        self.assertEqual(bytes(self.fake.received_by_tiktok), self.data)
        payload = self.fake.init_payload
        self.assertEqual(payload["post_info"]["privacy_level"], "SELF_ONLY")
        self.assertEqual(payload["source_info"]["video_size"], len(self.data))
        self.assertEqual(payload["source_info"]["total_chunk_count"], -(-len(self.data) // pub.CHUNK_SIZE))
        self.assertEqual(uploader.wait_until_done(publish_id, timeout=30, interval=0), "PUBLISH_COMPLETE")

    def test_tiktok_rejection_is_reported_with_reason(self):
        tokens = pub.TokenSet(access_token="access-1", refresh_token="r", expires_at=time.time() + 3600)
        uploader = pub.TikTokUploader(tokens, base=self.fake.url(""), sleep=self.no_sleep)
        self.fake.tiktok_fail = True
        with self.assertRaises(pub.PublishError) as ctx:
            uploader.wait_until_done("pub-1", timeout=5, interval=0)
        self.assertIn("unaudited_client", str(ctx.exception))

    def test_invalid_privacy_is_refused_before_network(self):
        tokens = pub.TokenSet(access_token="access-1")
        with self.assertRaises(pub.PublishError):
            pub.TikTokUploader(tokens, base=self.fake.url("")).upload(self.video, "x", privacy="EVERYONE_NOW")
        self.assertEqual(self.fake.calls, [])

    def test_unauthorized_without_refresh_gives_clear_error(self):
        tokens = pub.TokenSet(access_token="wrong", refresh_token="")
        uploader = pub.YouTubeUploader(tokens, base=self.fake.url(""), sleep=self.no_sleep)
        with self.assertRaises(pub.PublishError) as ctx:
            uploader.status("vid123")
        self.assertIn("401", str(ctx.exception))

    def test_credentials_file_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "oauth.json"
            path.write_text(json.dumps({"youtube": {"client_id": "a", "client_secret": "b"},
                                        "tiktok": {"client_key": "k", "client_secret": "s"}}), encoding="utf-8")
            creds = pub.load_app_credentials(path)
            self.assertEqual(creds["youtube"].client_id, "a")
            self.assertEqual(creds["tiktok"].client_id, "k")
            self.assertEqual(pub.load_app_credentials(Path(tmp) / "none.json"), {})


class PublicationHistoryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "p.sqlite3")

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_status_changes_are_recorded(self):
        pid = self.db.add_publication("youtube", "/clips/a.mp4", "Тест", "описание", "private")
        self.assertEqual(self.db.get_publication(pid)["status"], "queued")
        self.db.update_publication(pid, status="processing", attempts=1)
        self.db.update_publication(pid, status="published", remote_id="vid1", error="")
        row = self.db.get_publication(pid)
        self.assertEqual((row["status"], row["remote_id"], row["attempts"]), ("published", "vid1", 1))
        self.assertEqual(len(self.db.list_publications()), 1)

    def test_only_known_fields_can_be_updated(self):
        pid = self.db.add_publication("tiktok", "/clips/a.mp4", "T", "", "SELF_ONLY")
        with self.assertRaises(ValueError):
            self.db.update_publication(pid, file_path="/evil")

    def test_v3_database_gets_publication_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v3.sqlite3"
            conn = sqlite3.connect(path)
            conn.executescript(dbmod._SCHEMA + dbmod._LIBRARY_SCHEMA + dbmod._EDITOR_SCHEMA + "PRAGMA user_version = 3;")
            conn.close()
            db = Database(path)
            self.assertEqual(db.conn.execute("PRAGMA user_version").fetchone()[0], dbmod.SCHEMA_VERSION)
            self.assertEqual(db.list_publications(), [])
            db.close()


if __name__ == "__main__":
    unittest.main()
