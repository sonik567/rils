# Регистрация приложений для публикации (YouTube и TikTok)

Rils публикует ролики через официальные API. Для этого нужны ключи вашего приложения
в Google Cloud и TikTok for Developers. Ключи хранятся только на вашем компьютере.

## 1. Общее

Оба сервиса вызывают один и тот же адрес после входа. Используйте его точно:

    http://127.0.0.1:8765/callback

Rils во время входа временно слушает порт 8765 на этом компьютере. Если порт занят,
закройте программу, которая его использует.

## 2. YouTube (Google Cloud)

1. Откройте https://console.cloud.google.com и создайте проект (например, `rils`).
2. APIs & Services → Library → включите **YouTube Data API v3**.
3. APIs & Services → OAuth consent screen:
   - User type: External (для личного использования подойдёт Testing).
   - Добавьте свой Google-аккаунт в Test users.
   - Scopes: `https://www.googleapis.com/auth/youtube.upload` и `https://www.googleapis.com/auth/youtube.readonly`.
4. APIs & Services → Credentials → Create credentials → OAuth client ID:
   - Application type: **Desktop app**.
   - Скопируйте Client ID и Client secret.
5. Квота: по умолчанию 10 000 единиц в сутки. Загрузка видео стоит около 1 600 единиц,
   то есть примерно шесть загрузок в день.

Режим Testing: токен истекает через 7 дней, тогда войдите заново в Rils.
Публикация в YouTube Shorts: вертикальный ролик до 60 секунд; Rils добавляет `#Shorts` в описание.

## 3. TikTok (TikTok for Developers)

1. Откройте https://developers.tiktok.com → Manage apps → Create app.
2. Добавьте продукт **Content Posting API** и включите scopes `video.upload` и `video.publish`.
3. В настройках приложения добавьте Redirect URI `http://127.0.0.1:8765/callback`.
4. Скопируйте **Client key** и **Client secret**.

Ограничение: неаудированное приложение TikTok может публиковать только с видимостью
«Только я» (SELF_ONLY). Публичная публикация доступна после аудита приложения TikTok.
Подайте заявку на аудит в разделе приложения, когда будете готовы публиковать публично.
Rils не обходит это ограничение.

## 4. Файл ключей

Создайте файл `oauth.json` в папке данных Rils:

- macOS: `~/Library/Application Support/AIVideoEditor/oauth.json`
- Windows: `%APPDATA%\AIVideoEditor\oauth.json`

Или укажите путь в переменной окружения `RILS_OAUTH_FILE`.

Содержимое:

```json
{
  "youtube": {
    "client_id": "ВАШ_CLIENT_ID.apps.googleusercontent.com",
    "client_secret": "ВАШ_CLIENT_SECRET"
  },
  "tiktok": {
    "client_key": "ВАШ_CLIENT_KEY",
    "client_secret": "ВАШ_CLIENT_SECRET"
  }
}
```

Блок можно не заполнять, если платформа не нужна. Кнопка «Подключить» для неё будет неактивна.

## 5. Вход в Rils

1. Раздел «Публикация» → «Подключить» у нужной платформы.
2. Откроется браузер. Войдите и разрешите доступ.
3. Вкладка покажет «Вход выполнен». Вернитесь в Rils: статус станет «подключено».

Токены сохраняются в базе Rils. Чтобы отозвать доступ, нажмите «Отключить» и удалите
приложение в настройках Google (myaccount.google.com → Безопасность → Сторонние доступы)
или TikTok.

## 6. Что проверить после регистрации

- Вход в YouTube открывает страницу Google и возвращает статус «подключено».
- Публикация тестового ролика в «Личное» (YouTube) или «Только я» (TikTok) появляется в истории.
- Статус в истории меняется на «опубликовано» (TikTok) или «обработка» (YouTube).

Если вход не проходит, проверьте точное совпадение Redirect URI и что ваш аккаунт
добавлен в Test users (YouTube, режим Testing).
