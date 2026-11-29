"""Публикация роликов в YouTube Shorts и TikTok через официальные API.

Только стандартная библиотека (urllib), без новых зависимостей.

Общее:
- OAuth 2.0 с PKCE. Браузер открывает страницу входа, ответ приходит на
  http://127.0.0.1:8765/callback. Токены хранятся в файле secrets.json в папке данных (только для владельца).
- Повторы при 429 и 5xx с нарастающей паузой; при 401 токен обновляется по refresh_token.
- Загрузка видео по частям с докачкой (YouTube — resumable, TikTok — chunked PUT).

Ограничения, которые задаёт сама платформа:
- TikTok: неаудированные клиенты могут публиковать только с видимостью SELF_ONLY
  (видно только владельцу). Публичная публикация требует аудита приложения TikTok.
  Код выбирает видимость из настроек, но для неаудированного приложения TikTok вернёт ошибку.
- YouTube: квота API ограничена; загрузка одного видео расходует большую часть суточной квоты.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable

REDIRECT_PORT = 8765
REDIRECT_URI = f"http://127.0.0.1:{REDIRECT_PORT}/callback"
CHUNK_SIZE = 8 * 1024 * 1024  # кратно 256 КБ, как требует YouTube
MAX_RETRIES = 4
TIMEOUT = 60

GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_API = "https://www.googleapis.com"
YOUTUBE_SCOPES = ("https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly")

TIKTOK_AUTH = "https://www.tiktok.com/v2/auth/authorize/"
TIKTOK_API = "https://open.tiktokapis.com"
TIKTOK_SCOPES = ("video.upload", "video.publish")

PRIVACY_YOUTUBE = ("public", "unlisted", "private")
PRIVACY_TIKTOK = ("SELF_ONLY", "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR")


class PublishError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable


# HTTP

def _send(req: urllib.request.Request, timeout: float = TIMEOUT) -> tuple[int, dict[str, str], bytes]:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - адреса задают API платформ
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp else b""
        headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return exc.code, headers, body
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PublishError(f"Сеть недоступна: {exc}", retryable=True) from exc


def with_retries(call: Callable[[], tuple[int, dict[str, str], bytes]], sleep: Callable[[float], None] = time.sleep):
    delay = 1.0
    for attempt in range(MAX_RETRIES + 1):
        try:
            status, headers, body = call()
        except PublishError as exc:
            if not exc.retryable or attempt == MAX_RETRIES:
                raise
            sleep(delay)
            delay *= 2
            continue
        if status in (429, 500, 502, 503, 504) and attempt < MAX_RETRIES:
            sleep(delay)
            delay *= 2
            continue
        return status, headers, body
    raise PublishError("Исчерпаны попытки")


def _json(status: int, body: bytes, what: str) -> dict:
    try:
        data = json.loads(body.decode("utf-8") or "{}")
    except ValueError:
        data = {}
    if status >= 400:
        message = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else data.get("error")
        message = message or data.get("error_description") or data.get("message") or body[:200].decode("utf-8", "replace")
        raise PublishError(f"{what}: {message} (код {status})", status=status, retryable=status in (429, 500, 503))
    return data


# OAuth 2.0 с PKCE

@dataclass
class AppCredentials:
    client_id: str  # для TikTok это client_key
    client_secret: str


@dataclass
class TokenSet:
    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0
    open_id: str = ""  # для TikTok — идентификатор пользователя

    def expired(self, margin: float = 60) -> bool:
        return bool(self.expires_at) and time.time() > self.expires_at - margin

    def to_dict(self) -> dict:
        return {"access_token": self.access_token, "refresh_token": self.refresh_token,
                "expires_at": self.expires_at, "open_id": self.open_id}

    @classmethod
    def from_dict(cls, data: dict) -> "TokenSet":
        return cls(access_token=str(data.get("access_token", "")), refresh_token=str(data.get("refresh_token", "")),
                   expires_at=float(data.get("expires_at", 0) or 0), open_id=str(data.get("open_id", "")))


def make_pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


@dataclass
class OAuthPlatform:
    name: str
    auth_url: str
    token_url: str
    scopes: tuple[str, ...]
    key_param: str  # client_id или client_key
    scope_sep: str  # пробел для Google, запятая для TikTok


def youtube_platform(auth_url: str = GOOGLE_AUTH, token_url: str = GOOGLE_TOKEN) -> OAuthPlatform:
    return OAuthPlatform("youtube", auth_url, token_url, YOUTUBE_SCOPES, "client_id", " ")


def tiktok_platform(auth_url: str = TIKTOK_AUTH, token_url: str = f"{TIKTOK_API}/v2/oauth/token/") -> OAuthPlatform:
    return OAuthPlatform("tiktok", auth_url, token_url, TIKTOK_SCOPES, "client_key", ",")


def authorize_url(platform: OAuthPlatform, creds: AppCredentials, state: str, challenge: str,
                  redirect_uri: str = REDIRECT_URI) -> str:
    params = {
        "response_type": "code",
        platform.key_param: creds.client_id,
        "redirect_uri": redirect_uri,
        "scope": platform.scope_sep.join(platform.scopes),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if platform.name == "youtube":
        params.update({"access_type": "offline", "prompt": "consent"})
    return f"{platform.auth_url}?{urllib.parse.urlencode(params)}"


def _token_request(platform: OAuthPlatform, creds: AppCredentials, form: dict) -> TokenSet:
    body = urllib.parse.urlencode({platform.key_param: creds.client_id, "client_secret": creds.client_secret, **form})
    req = urllib.request.Request(platform.token_url, data=body.encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    status, _headers, raw = with_retries(lambda: _send(req))
    data = _json(status, raw, "Вход не выполнен")
    if "access_token" not in data:
        raise PublishError("В ответе нет access_token")
    return TokenSet(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token", ""),
        expires_at=time.time() + float(data.get("expires_in", 3600)),
        open_id=str(data.get("open_id", "")),
    )


def exchange_code(platform: OAuthPlatform, creds: AppCredentials, code: str, verifier: str,
                  redirect_uri: str = REDIRECT_URI) -> TokenSet:
    return _token_request(platform, creds, {"grant_type": "authorization_code", "code": code,
                                            "code_verifier": verifier, "redirect_uri": redirect_uri})


def refresh_tokens(platform: OAuthPlatform, creds: AppCredentials, tokens: TokenSet) -> TokenSet:
    if not tokens.refresh_token:
        raise PublishError("Нет refresh_token: войдите в аккаунт заново", status=401)
    new = _token_request(platform, creds, {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token})
    if not new.open_id:
        new.open_id = tokens.open_id
    if not new.refresh_token:
        new.refresh_token = tokens.refresh_token
    return new


class CallbackServer:
    """Ждёт одного запроса с кодом на 127.0.0.1:REDIRECT_PORT."""

    def __init__(self, port: int = REDIRECT_PORT) -> None:
        self.result: dict[str, str] = {}
        self._done = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - имя из http.server
                query = urllib.parse.urlparse(self.path)
                if query.path != "/callback":
                    self.send_response(404)
                    self.end_headers()
                    return
                params = {k: v[0] for k, v in urllib.parse.parse_qs(query.query).items()}
                outer.result = params
                outer._done.set()
                body = "<html><body><p>Вход выполнен. Можно закрыть эту вкладку и вернуться в Rils.</p></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))

            def log_message(self, *_args):  # без вывода в консоль
                return

        self._server = HTTPServer(("127.0.0.1", port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    def wait(self, timeout: float = 180) -> dict[str, str]:
        if not self._done.wait(timeout):
            raise PublishError("Не дождались ответа от браузера. Повторите вход.")
        return self.result


def login(platform: OAuthPlatform, creds: AppCredentials, open_browser: Callable[[str], None],
          timeout: float = 180, port: int = REDIRECT_PORT) -> TokenSet:
    """Полный вход: открывает страницу, ловит код, меняет его на токены. Проверяет state."""
    verifier, challenge = make_pkce()
    state = secrets.token_urlsafe(16)
    redirect = f"http://127.0.0.1:{port}/callback"
    with CallbackServer(port) as server:
        open_browser(authorize_url(platform, creds, state, challenge, redirect))
        params = server.wait(timeout)
    if params.get("state") != state:
        raise PublishError("Ответ входа не совпадает с запросом (state). Повторите вход.")
    if "error" in params:
        raise PublishError(f"Вход отклонён: {params.get('error_description') or params['error']}")
    code = params.get("code")
    if not code:
        raise PublishError("В ответе нет кода авторизации")
    return exchange_code(platform, creds, code, verifier, redirect)


# YouTube

class YouTubeUploader:
    def __init__(self, tokens: TokenSet, creds: AppCredentials | None = None, base: str = GOOGLE_API,
                 platform: OAuthPlatform | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        self.tokens = tokens
        self.creds = creds
        self.base = base.rstrip("/")
        self.platform = platform or youtube_platform()
        self._sleep = sleep

    def _auth(self) -> dict[str, str]:
        if self.tokens.expired() and self.creds is not None:
            self.tokens = refresh_tokens(self.platform, self.creds, self.tokens)
        return {"Authorization": f"Bearer {self.tokens.access_token}"}

    def _call(self, req_factory: Callable[[dict[str, str]], urllib.request.Request]) -> tuple[int, dict[str, str], bytes]:
        def attempt():
            status, headers, body = _send(req_factory(self._auth()))
            if status == 401 and self.creds is not None:
                self.tokens = refresh_tokens(self.platform, self.creds, self.tokens)
                status, headers, body = _send(req_factory(self._auth()))
            return status, headers, body
        return with_retries(attempt, sleep=self._sleep)

    def upload(self, path: Path, title: str, description: str = "", privacy: str = "private",
               progress: Callable[[float], None] | None = None) -> str:
        if privacy not in PRIVACY_YOUTUBE:
            raise PublishError(f"Неизвестная видимость: {privacy}")
        size = Path(path).stat().st_size
        meta = {
            "snippet": {"title": title[:100], "description": description[:5000], "categoryId": "22"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
        }
        payload = json.dumps(meta).encode("utf-8")

        def init(headers):
            h = {**headers, "Content-Type": "application/json; charset=UTF-8",
                 "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"}
            return urllib.request.Request(
                f"{self.base}/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                data=payload, method="POST", headers=h)

        status, headers, body = self._call(init)
        if status >= 400:
            _json(status, body, "Не удалось начать загрузку")
        session = headers.get("location")
        if not session:
            raise PublishError("YouTube не вернул адрес сессии загрузки")

        video_id = self._send_chunks(session, Path(path), size, progress)
        return video_id

    def _send_chunks(self, session: str, path: Path, size: int, progress) -> str:
        offset = 0
        with open(path, "rb") as fh:
            while offset < size:
                fh.seek(offset)
                chunk = fh.read(CHUNK_SIZE)
                end = offset + len(chunk) - 1

                def put(headers, chunk=chunk, offset=offset, end=end):
                    h = {**headers, "Content-Length": str(len(chunk)),
                         "Content-Range": f"bytes {offset}-{end}/{size}", "Content-Type": "video/mp4"}
                    return urllib.request.Request(session, data=chunk, method="PUT", headers=h)

                status, headers, body = self._call(put)
                if status in (200, 201):
                    data = _json(status, body, "Загрузка не завершена")
                    if progress:
                        progress(1.0)
                    return str(data.get("id", ""))
                if status == 308:
                    rng = headers.get("range")  # например bytes=0-8388607
                    offset = int(rng.split("-")[1]) + 1 if rng else offset + len(chunk)
                    if progress:
                        progress(offset / size)
                    continue
                _json(status, body, "Ошибка загрузки")
        raise PublishError("Загрузка не вернула идентификатор видео")

    def status(self, video_id: str) -> str:
        def req(headers):
            return urllib.request.Request(f"{self.base}/youtube/v3/videos?part=status,processingDetails&id={video_id}",
                                          headers=headers)
        status, _h, body = self._call(req)
        data = _json(status, body, "Не удалось получить статус")
        items = data.get("items") or []
        if not items:
            return "not_found"
        return str(items[0].get("status", {}).get("uploadStatus", "unknown"))

    def check_channel(self) -> tuple[str, str]:
        """Проверка подключения: возвращает (id канала, название). Без канала — ошибка."""
        def req(headers):
            return urllib.request.Request(f"{self.base}/youtube/v3/channels?part=snippet&mine=true", headers=headers)
        status, _h, body = self._call(req)
        data = _json(status, body, "Проверка аккаунта YouTube не прошла")
        items = data.get("items") or []
        if not items:
            raise PublishError("Этот Google-аккаунт не привязан к каналу YouTube. Создайте канал и подключите снова.",
                               status=404)
        item = items[0]
        return str(item.get("id", "")), str(item.get("snippet", {}).get("title", ""))


# TikTok

class TikTokUploader:
    def __init__(self, tokens: TokenSet, creds: AppCredentials | None = None, base: str = TIKTOK_API,
                 platform: OAuthPlatform | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        self.tokens = tokens
        self.creds = creds
        self.base = base.rstrip("/")
        self.platform = platform or tiktok_platform()
        self._sleep = sleep

    def _call(self, make: Callable[[dict[str, str]], urllib.request.Request]):
        def attempt():
            if self.tokens.expired() and self.creds is not None:
                self.tokens = refresh_tokens(self.platform, self.creds, self.tokens)
            headers = {"Authorization": f"Bearer {self.tokens.access_token}"}
            status, h, body = _send(make(headers))
            if status == 401 and self.creds is not None:
                self.tokens = refresh_tokens(self.platform, self.creds, self.tokens)
                headers = {"Authorization": f"Bearer {self.tokens.access_token}"}
                status, h, body = _send(make(headers))
            return status, h, body
        return with_retries(attempt, sleep=self._sleep)

    def upload(self, path: Path, title: str, privacy: str = "SELF_ONLY",
               progress: Callable[[float], None] | None = None) -> str:
        if privacy not in PRIVACY_TIKTOK:
            raise PublishError(f"Неизвестная видимость: {privacy}")
        size = Path(path).stat().st_size
        chunk_count = max(1, -(-size // CHUNK_SIZE))
        chunk_size = CHUNK_SIZE if chunk_count > 1 else size
        body = json.dumps({
            "post_info": {"title": title[:2200], "privacy_level": privacy,
                          "disable_duet": False, "disable_comment": False, "disable_stitch": False},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk_size,
                            "total_chunk_count": chunk_count},
        }).encode("utf-8")

        def init(headers):
            h = {**headers, "Content-Type": "application/json; charset=UTF-8"}
            return urllib.request.Request(f"{self.base}/v2/post/publish/video/init/", data=body, method="POST", headers=h)

        status, h, raw = self._call(init)
        data = _json(status, raw, "Не удалось начать публикацию")
        publish_id = data.get("data", {}).get("publish_id")
        upload_url = data.get("data", {}).get("upload_url")
        if not publish_id or not upload_url:
            raise PublishError("TikTok не вернул идентификатор публикации или адрес загрузки")

        with open(path, "rb") as fh:
            for index in range(chunk_count):
                start = index * chunk_size
                fh.seek(start)
                chunk = fh.read(chunk_size if index < chunk_count - 1 else size - start)
                end = start + len(chunk) - 1
                put_status, put_h, put_body = with_retries(lambda chunk=chunk, start=start, end=end: _send(
                    urllib.request.Request(upload_url, data=chunk, method="PUT", headers={
                        "Content-Type": "video/mp4", "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {start}-{end}/{size}"})), sleep=self._sleep)
                if put_status not in (200, 201, 206):
                    _json(put_status, put_body, "Ошибка загрузки файла")
                if progress:
                    progress((index + 1) / chunk_count)
        return str(publish_id)

    def status(self, publish_id: str) -> tuple[str, str]:
        """Возвращает (статус, причина). Статус PUBLISH_COMPLETE или FAILED — окончательный."""
        def req(headers):
            h = {**headers, "Content-Type": "application/json; charset=UTF-8"}
            return urllib.request.Request(f"{self.base}/v2/post/publish/status/fetch/",
                                          data=json.dumps({"publish_id": publish_id}).encode(), method="POST", headers=h)
        status, _h, raw = self._call(req)
        data = _json(status, raw, "Не удалось получить статус")
        info = data.get("data", {})
        return str(info.get("status", "UNKNOWN")), str(info.get("fail_reason", ""))

    def check_user(self) -> tuple[str, str]:
        """Проверка подключения: возвращает (open_id, отображаемое имя) из user/info."""
        def req(headers):
            return urllib.request.Request(f"{self.base}/v2/user/info/?fields=open_id,display_name", headers=headers)
        status, _h, body = self._call(req)
        data = _json(status, body, "Проверка аккаунта TikTok не прошла")
        error = data.get("error") or {}
        if isinstance(error, dict) and error.get("code") not in (None, "", "ok"):
            raise PublishError(f"Проверка аккаунта TikTok не прошла: {error.get('message') or error.get('code')}",
                               status=401 if error.get("code") == "access_token_invalid" else None)
        user = (data.get("data") or {}).get("user") or {}
        open_id = str(user.get("open_id", ""))
        if not open_id:
            raise PublishError("TikTok не вернул идентификатор пользователя")
        return open_id, str(user.get("display_name", ""))

    def wait_until_done(self, publish_id: str, timeout: float = 600, interval: float = 5.0) -> str:
        end = time.time() + timeout
        while time.time() < end:
            state, reason = self.status(publish_id)
            if state == "PUBLISH_COMPLETE":
                return state
            if state == "FAILED":
                raise PublishError(f"TikTok отклонил публикацию: {reason or 'без причины'}")
            self._sleep(interval)
        raise PublishError("TikTok не завершил обработку за отведённое время. Проверьте статус позже.")


def load_app_credentials(path: Path) -> dict[str, AppCredentials]:
    """Читает ключи приложений из JSON, который создаёт владелец по docs/OAUTH_SETUP.md."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, AppCredentials] = {}
    for name, key_name in (("youtube", "client_id"), ("tiktok", "client_key")):
        block = data.get(name) or {}
        if block.get(key_name) and block.get("client_secret"):
            out[name] = AppCredentials(client_id=block[key_name], client_secret=block["client_secret"])
    return out


def env_path_override() -> Path | None:
    value = os.environ.get("RILS_OAUTH_FILE")
    return Path(value) if value else None


# Диагностика ключей приложения: что именно не найдено и где это взять

KEY_NAMES = {
    "youtube": ("client_id", "client_secret"),
    "tiktok": ("client_key", "client_secret"),
}
KEY_SOURCES = {
    "youtube": "Google Cloud Console → APIs & Services → Credentials → OAuth client ID (тип «Desktop app»)",
    "tiktok": "TikTok for Developers → My Apps → ваше приложение → Credentials (client key и client secret)",
}
PLATFORM_TITLES = {"youtube": "YouTube Shorts", "tiktok": "TikTok"}


@dataclass(frozen=True)
class KeyProblem:
    platform: str
    missing: tuple[str, ...]
    file: str  # путь к файлу с ключами, который проверяли
    file_exists: bool

    def message(self) -> str:
        title = PLATFORM_TITLES[self.platform]
        if not self.file_exists:
            return (f"Ключи {title} не найдены: файла нет ({self.file}). Создайте его по docs/OAUTH_SETUP.md "
                    f"и впишите ключи. Взять: {KEY_SOURCES[self.platform]}.")
        names = " и ".join(f"«{self.platform}.{k}»" for k in self.missing)
        return (f"Ключи {title} не найдены: в {self.file} нет {names}. Взять: {KEY_SOURCES[self.platform]}. "
                "Вписать в этот файл и нажать «Проверить ключи».")


def key_problems(path: Path) -> dict[str, KeyProblem]:
    """Для каждой платформы: что не хватает в файле ключей. Пустой словарь — всё на месте."""
    path = Path(path)
    if not path.exists():
        return {p: KeyProblem(p, KEY_NAMES[p], str(path), False) for p in KEY_NAMES}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return {p: KeyProblem(p, KEY_NAMES[p], str(path), True) for p in KEY_NAMES}
    problems: dict[str, KeyProblem] = {}
    for platform, keys in KEY_NAMES.items():
        block = data.get(platform) if isinstance(data, dict) else None
        block = block if isinstance(block, dict) else {}
        missing = tuple(k for k in keys if not str(block.get(k, "")).strip())
        if missing:
            problems[platform] = KeyProblem(platform, missing, str(path), True)
    return problems
