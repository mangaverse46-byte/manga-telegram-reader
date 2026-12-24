# Manga Telegram Reader

A small HTTPS Telegram Mini App reader service intended to run on Railway separately from the Telegram bot.

## What it does

- Hosts the in-Telegram chapter reader at `/reader/{token}`.
- Validates Telegram Mini App `initData` with the bot token on every data request.
- Creates short-lived sessions through a private bot-to-reader API.
- Keeps reading free: this service does not create PDFs or handle PDF credits.
- Expires sessions after the configured TTL (default: two hours).

## Deploy on Railway

1. Create a new Railway project and deploy this GitHub repository.
2. Add these Railway Variables:

| Variable | Value |
|---|---|
| `BOT_TOKEN` | The exact token of the Telegram bot |
| `READER_API_KEY` | A long random secret shared only with the bot |
| `PUBLIC_BASE_URL` | The public Railway HTTPS domain, e.g. `https://your-service.up.railway.app` |
| `SESSION_TTL` | Optional; default `7200` seconds |
| `SESSION_DB_PATH` | Optional; set to `/data/reader_sessions.sqlite3` for a Railway Volume mounted at `/data` |

3. In Railway, generate a public domain for the service. Put that exact HTTPS origin in `PUBLIC_BASE_URL`.
4. Add a Railway Volume to this reader service with mount path `/data`. Keep `SESSION_DB_PATH=/data/reader_sessions.sqlite3` in Variables. This is separate from the bot service.
5. Deploy. Check `https://YOUR-DOMAIN/health`; it should return `ok: true` and `database: "ok"`. The response also reports the active session count and configured TTL (but never exposes the API key or full filesystem path).

Do not commit `.env`, bot tokens, or the internal API key.

## Bot integration contract

The bot creates a session with:

```http
POST https://YOUR-DOMAIN/api/internal/sessions
X-Reader-Key: YOUR_READER_API_KEY
Content-Type: application/json
```

Example JSON:

```json
{
  "user_id": 123456789,
  "title": "Manga title",
  "chapters": [
    {
      "title": "Chapter 31",
      "images": [
        "https://images.example.org/page-001.jpg",
        "https://images.example.org/page-002.jpg"
      ]
    }
  ]
}
```

Successful response:

```json
{
  "token": "opaque-session-token",
  "url": "https://YOUR-DOMAIN/reader/opaque-session-token",
  "expires_in": 7200
}
```

The bot sends the returned `url` as a Telegram `WebAppInfo` button. The browser sends Telegram's `initData` in the `X-Telegram-Init-Data` header.

**Important integration note:** the current bot-side reader extracts chapter image URLs using its source adapters. This service accepts those resolved HTTPS image URLs; the bot must call its existing image extractor and then create the session using the contract above. This first version transfers image URL lists to the reader service, not image files. Keep the bot's existing PDF path unchanged.

## Limits

- Up to 100 chapters per session.
- Up to 300 images per chapter and 3,000 images per session.
- HTTPS image URLs only.
- Sessions are stored in SQLite. Attach a Railway Volume mounted at `/data` and set `SESSION_DB_PATH=/data/reader_sessions.sqlite3` to preserve sessions across deploys and restarts. Without a mounted volume, the SQLite file lives in the container filesystem and may be lost when Railway replaces the container. This configuration is designed for one service replica. The service verifies each new session after writing it and logs session creation/storage failures; `/health` checks database connectivity.
