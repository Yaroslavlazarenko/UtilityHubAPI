# UtilityHubAPI

A self-hosted FastAPI backend that bundles utility microservices behind a single API key-protected server. Designed as a companion backend for [ai-web-client](https://github.com/Yaroslavlazarenko/ai-web-client) and other AI frontends that need YouTube subtitles, real-time speech-to-text, Edge TTS, temporary cloud storage, Google OAuth token management, and shareable configuration presets.

## Features

| Module | Description |
|---|---|
| **Subtitles** | Lists and downloads YouTube/video subtitles as cleaned plain text via `yt-dlp` (with Deno EJS, player-client fallbacks, cookie isolation, and direct timedtext fallback). Automatically rejects active live streams. |
| **Audio Transcription** | Real-time speech-to-text via **ElevenLabs Scribe Realtime** — both file upload (SSE stream) and bidirectional WebSocket streaming. |
| **Text-to-Speech (Edge TTS)** | Speech synthesis via Microsoft Edge Neural voices with automatic language detection, rate/volume/pitch controls, streaming MP3 output, and cached voice/language catalogs. |
| **Google Cloud Storage** | v4 signed PUT upload URLs, object existence checks, Gemini-ready file registration, optional startup cleanup, and size-bounded sliding-window eviction. |
| **Google OAuth** | Per-browser OAuth2 authorization code flow with atomic private (`0600`) token storage and silent refresh. |
| **Configuration Sharing** | Persistent share links, dynamically assembled live invite presets, key-bound revocable invites, and backend-managed markdown skills. |
| **System** | Liveness probe (`/health`), on-demand & scheduled `yt-dlp` upgrades, and SSRF-protected remote MIME type detection. |

All optional integrations degrade gracefully when their credentials are omitted — the server still starts and serves the remaining endpoints.

## Architecture

```text
app/
├── main.py                  # FastAPI factory, lifespan (shared httpx pool & background tasks), CORS
├── config.py                # Typed immutable Settings loaded from env / optional .env
├── security.py              # Constant-time API key verification (HTTP & WebSocket)
├── dependencies.py          # Shared FastAPI dependencies (pooled httpx.AsyncClient)
├── schemas/                 # Pydantic request models
│   ├── gcs.py
│   ├── share.py
│   └── tts.py
├── routers/                 # Thin HTTP / WebSocket route handlers
│   ├── audio.py             # /transcribe, /ws/transcribe
│   ├── gcs.py               # /gcs/*
│   ├── google_auth.py       # /auth/google/*
│   ├── share.py             # /share/*
│   ├── subtitles.py         # /list-subtitles, /get-subtitles
│   ├── system.py            # /health, /update, /get-mime-type
│   └── tts.py               # /tts/*
├── services/                # Business logic, external clients & persistence
│   ├── audio.py             # ElevenLabs client & ffmpeg PCM conversion
│   ├── gcs.py               # GCS bucket manager & blob-name sanitization
│   ├── google_auth.py       # Google OAuth2 exchange/refresh & token store
│   ├── share.py             # Share store, live invites & managed skill loader
│   ├── subtitles.py         # yt-dlp runner, client fallbacks & timedtext fetch
│   ├── tts.py               # Language/voice detection, normalization & voice cache
│   └── updater.py           # Non-blocking yt-dlp updater task
└── utils/                   # Cross-cutting utilities
    ├── storage.py           # Thread-safe atomic JSON file store (fsync + os.replace)
    ├── text.py              # VTT/SRT/JSON3/XML subtitle cleaning helpers
    └── url_safety.py        # SSRF validation & redirect-checked header probing
```

## API Endpoints

All endpoints require an API key via the `X-API-Key` header (preferred) or `api_key` query parameter, except `/health`, `/auth/google/login`, `/auth/google/callback`, and `/share/{token}`.

| Area | Method & Path | Auth | Description |
|---|---|---|---|
| **System** | `GET /health` | Public | Liveness probe (`{"status": "ok"}`) |
| | `POST /update` | API key | Upgrade `yt-dlp` via `pip` and restart if updated |
| | `GET /get-mime-type?url=<url>` | API key | Detect remote file MIME type (SSRF-checked) |
| **Subtitles** | `GET /list-subtitles?url=<url>` | API key | List manual and automatic subtitle languages |
| | `GET /get-subtitles?url=<url>&lang=orig` | API key | Return cleaned plain-text subtitles |
| **Audio STT** | `POST /transcribe` | API key | Upload an audio file and stream SSE transcription events |
| | `WS /ws/transcribe` | API key | Bidirectional PCM 16 kHz mono streaming STT |
| **TTS** | `POST /tts` | API key | Synthesize speech to streaming MP3 (`audio/mpeg`) |
| | `GET /tts?text=...` | API key | Streaming MP3 synthesis via query params (for `<audio>`) |
| | `GET /tts/voices` | API key | List/filter available Edge Neural voices |
| | `GET /tts/languages` | API key | List aggregated languages with voice counts |
| **GCS** | `POST /gcs/generate-upload-url` | API key | Generate a v4 signed PUT upload URL |
| | `POST /gcs/check-files` | API key | Check which file references are missing in the bucket |
| | `POST /gcs/register-file` | API key | Return public URL & MIME type for an existing object |
| **Google OAuth** | `GET /auth/google/login?client_id=<id>` | Public | Redirect to Google OAuth consent screen |
| | `GET /auth/google/callback` | Public | OAuth callback; persists tokens keyed by `state` |
| | `GET /auth/google/token` | API key | Return/refresh access token for `X-Client-ID` |
| | `POST /auth/google/disconnect` | API key | Remove stored tokens for `X-Client-ID` |
| **Sharing** | `POST /share` | API key | Save a static or live shared configuration snapshot |
| | `GET /share/live-token` | API key | Return or create the canonical live invite token |
| | `POST /share/key-invite` | API key | Create, reuse, or rotate a key-bound live invite token |
| | `GET /share/managed-skills` | API key | List markdown skills from `<DATA_DIR>/skills` |
| | `GET /share/{token}` | Public | Fetch shared config or resolve a live invite |

Interactive OpenAPI documentation is available at `/docs` once running.

## Quick Start

### Docker Compose (Recommended)

```bash
git clone https://github.com/Yaroslavlazarenko/UtilityHubAPI.git
cd UtilityHubAPI
cp .env.example .env
# Edit .env: set API_KEYS to a strong random secret and configure any optional services
docker compose up --build -d
```

Verify the server is running:

```bash
curl http://localhost:8000/health
curl -H "X-API-Key: your-api-key" \
  "http://localhost:8000/list-subtitles?url=https://www.youtube.com/watch?v=dQw4w9WgXcQ"
```

### Local Development

Requirements: Python 3.11+, `ffmpeg`, and `deno` (optional, recommended for `yt-dlp` YouTube challenge solving).

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
# Edit .env with your API_KEYS
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Run tests:

```bash
pytest
```

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `PORT` | `8000` | Host port exposed by Docker Compose |
| `API_KEYS` | *(empty)* | Comma-separated valid API keys (`API_KEY` is also accepted). Requests fail with `403` when empty. |
| `CORS_ORIGINS` | `*` | Comma-separated allowed CORS origins. Credentials are enabled only when explicit origins are set. |
| `ALLOW_PRIVATE_NETWORK_URLS` | `false` | Allow remote URL fetching to target private/loopback IP ranges (keep `false` in production). |
| `ENABLE_AUTO_UPDATE` | `true` | Run `pip install -U yt-dlp` every 24 hours and restart on upgrade. |
| `DATA_DIR` | `./data` | Directory for runtime JSON stores and managed skills. |
| `COOKIES_PATH` | `./cookies.txt` | Optional Netscape `cookies.txt` copied per request for `yt-dlp`. |
| `ELEVENLABS_API_KEY` | *(empty)* | ElevenLabs API key for `/transcribe` and `/ws/transcribe`. |
| `ELEVENLABS_BASE_URL` | *(empty)* | Optional proxy/base URL override for ElevenLabs. |
| `MAX_AUDIO_UPLOAD_BYTES` | `104857600` | Max upload size for `POST /transcribe` (100 MB). |
| `DEFAULT_TTS_VOICE` | `auto` | Default Edge TTS voice name or `auto` for language detection. |
| `GOOGLE_CLIENT_ID` | *(empty)* | Google OAuth2 client ID. |
| `GOOGLE_CLIENT_SECRET` | *(empty)* | Google OAuth2 client secret. |
| `BACKEND_URL` | `http://localhost:8000` | Public backend URL used for the Google OAuth callback URI. |
| `GCS_BUCKET_NAME` | *(empty)* | Google Cloud Storage bucket name. |
| `GOOGLE_APPLICATION_CREDENTIALS` | *(empty)* | Path to GCP service account key JSON. |
| `GCS_CLEAR_ON_STARTUP` | `true` | Wipe orphaned bucket objects on server startup. |
| `GCS_MAX_GENERAL_BYTES` | `104857600` | Max non-PDF GCS upload size (100 MB). |
| `GCS_MAX_PDF_BYTES` | `52428800` | Max PDF GCS upload size (50 MB). |
| `GCS_MAX_BUCKET_BYTES` | `4831838208` | Bucket eviction threshold (4.5 GB). |
| `INVITE_PRESET_FILE` | `<DATA_DIR>/invite_preset.json` | Optional preset JSON path (see `invite_preset.example.json`). |
| `MANAGED_SKILLS_DIR` | `<DATA_DIR>/skills` | Directory containing `*.md` managed skills. |
| `DEFAULT_SERVICE_KEY` | *(empty)* | Default key injected into env-built live invite presets. |
| `GATEWAY_BASE_URL` | *(empty)* | Provider gateway base URL for live model discovery and key-invite verification. |
| `MCP_RELAY_URL` | *(empty)* | Optional MCP relay base URL for live invites. |
| `UTILS_BASE_URL` | *(empty)* | Optional public tools backend URL for live invites. |
| `EXA_API_KEY` / `EXA_MCP_URL` | *(empty)* | Optional Exa MCP server config for env-built invites. |
| `E2B_API_KEY` / `E2B_MCP_URL` | *(empty)* | Optional E2B MCP server config for env-built invites. |
| `SEARCH_MCP_URL` | *(empty)* | Optional search MCP server URL for env-built invites. |
| `INVITE_PROVIDER_NAME` | `default` | Provider name matched when substituting personal keys. |
| `INVITE_DEFAULT_MODELS` | *(empty)* | Fallback comma-separated model list for env-built invites. |
| `INVITE_SELECTED_MODEL_ID` | *(empty)* | Optional default `selectedModelId` for env-built invites. |
| `INVITE_TITLE_MODEL_ID` | *(empty)* | Optional default `titleModelId` for env-built invites. |
| `INVITE_ALT_MODEL_ID` | *(empty)* | Optional default `altModelId` for env-built invites. |
| `CANONICAL_LIVE_TOKEN` | *(empty)* | Optional fixed token returned by `GET /share/live-token`. |
| `LEGACY_LIVE_TOKENS` | *(empty)* | Comma-separated legacy tokens always treated as live invites. |

## Audio Streaming Guide (`WS /ws/transcribe`)

Connect with your API key in the `X-API-Key` header (preferred) or `?api_key=<key>` query parameter:

1. Wait for `{"type": "session_started"}` before sending audio. If authentication fails, the server sends `{"type": "error", "error": "Unauthorized"}` and closes with code `1008`.
2. Send binary frames containing raw **PCM 16-bit signed little-endian, mono, 16 kHz** audio.
3. Receive JSON frames with `type`: `partial`, `committed` (includes `text` and `words`), `error` (includes optional `code`), or `closed`.
4. Optionally send `{"action": "commit"}` to flush the current utterance or `{"action": "stop"}` to commit and close.

## Optional Integrations

- **YouTube Cookies:** Export Netscape-format cookies from YouTube to `cookies.txt` and uncomment the volume mount in `compose.yml`. Cookies are copied into a per-request temp directory so concurrent requests do not race.
- **Live Invite Preset:** Copy `invite_preset.example.json` to `data/invite_preset.json` and customize it with your own service URLs and keys. Place `*.md` files under `data/skills/` to expose them via `GET /share/managed-skills`.
- **Google Cloud Storage:** Mount your service account key JSON (read-only) and set `GCS_BUCKET_NAME` and `GOOGLE_APPLICATION_CREDENTIALS`. Set `GCS_CLEAR_ON_STARTUP=false` if the bucket holds persistent objects.

## Security Notes

- **Never commit** `.env`, `gcp-key.json`, `cookies.txt`, or `data/` contents (`shared_configs.json`, `google_tokens.json`, `invite_preset.json`). All are ignored by `.gitignore` and `.dockerignore`.
- Set `API_KEYS` to strong random values (e.g. `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`). There are no hardcoded fallback keys.
- Restrict `CORS_ORIGINS` to your frontend origin(s) in production.
- Bind the service behind a TLS reverse proxy; by default `compose.yml` publishes only on `127.0.0.1`.
- Prefer the `X-API-Key` header over query parameters wherever clients support it so keys are less likely to appear in access logs.
- Remote URL endpoints (`/get-mime-type`, `/list-subtitles`, `/get-subtitles`) validate schemes and reject private/loopback/link-local IP targets by default to mitigate SSRF.

## License

[MIT](LICENSE) © 2026 Yaroslavlazarenko
