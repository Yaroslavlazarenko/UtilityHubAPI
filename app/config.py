"""Application configuration loaded from environment variables and optional .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def _parse_csv(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _parse_csv_set(raw: str | None) -> frozenset[str]:
    return frozenset(_parse_csv(raw))


load_dotenv(BASE_DIR / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    """Immutable application settings derived from environment variables."""

    # Server
    port: int = 8000
    cors_origins: tuple[str, ...] = ("*",)
    allow_private_network_urls: bool = False

    # Authentication (no hardcoded fallback keys)
    api_keys: frozenset[str] = field(default_factory=frozenset)

    # Paths
    data_dir: Path = BASE_DIR / "data"
    cookies_path: Path = BASE_DIR / "cookies.txt"

    # ElevenLabs STT
    elevenlabs_api_key: str = ""
    elevenlabs_base_url: str = ""
    max_audio_upload_bytes: int = 100 * 1024 * 1024  # 100 MB

    # Edge TTS
    default_tts_voice: str = "auto"

    # Google OAuth
    google_client_id: str = ""
    google_client_secret: str = ""
    backend_url: str = "http://localhost:8000"

    # Google Cloud Storage
    gcs_bucket_name: str = ""
    gcs_clear_on_startup: bool = False
    gcs_max_general_bytes: int = 100 * 1024 * 1024  # 100 MB
    gcs_max_pdf_bytes: int = 50 * 1024 * 1024  # 50 MB
    gcs_max_bucket_bytes: int = int(4.5 * 1024 * 1024 * 1024)  # 4.5 GB

    # Configuration sharing & live invites (all optional / operator-configured)
    invite_preset_file: Path | None = None
    managed_skills_dir: Path | None = None
    gateway_base_url: str = ""
    mcp_relay_url: str = ""
    utils_base_url: str = ""
    canonical_live_token: str = ""
    legacy_live_tokens: frozenset[str] = field(default_factory=frozenset)

    @property
    def google_redirect_uri(self) -> str:
        return f"{self.backend_url.rstrip('/')}/auth/google/callback"

    @property
    def google_tokens_file(self) -> Path:
        return self.data_dir / "google_tokens.json"

    @property
    def shares_file(self) -> Path:
        return self.data_dir / "shared_configs.json"

    @property
    def resolved_invite_preset_file(self) -> Path:
        return self.invite_preset_file or (self.data_dir / "invite_preset.json")

    @property
    def resolved_managed_skills_dir(self) -> Path:
        return self.managed_skills_dir or (self.data_dir / "skills")


def load_settings() -> Settings:
    """Build Settings from the current process environment."""
    data_dir_raw = os.getenv("DATA_DIR", "").strip()
    data_dir = Path(data_dir_raw) if data_dir_raw else (BASE_DIR / "data")

    cookies_raw = os.getenv("COOKIES_PATH", "").strip()
    cookies_path = Path(cookies_raw) if cookies_raw else (BASE_DIR / "cookies.txt")

    invite_preset_raw = os.getenv("INVITE_PRESET_FILE", "").strip()
    skills_dir_raw = os.getenv("MANAGED_SKILLS_DIR", "").strip()

    cors_raw = os.getenv("CORS_ORIGINS", "*")
    cors_origins = _parse_csv(cors_raw) or ("*",)

    # Support API_KEYS (preferred) or API_KEY (comma-separated, backward-compatible)
    api_keys_raw = os.getenv("API_KEYS") or os.getenv("API_KEY", "")

    return Settings(
        port=_parse_int(os.getenv("PORT"), 8000),
        cors_origins=cors_origins,
        allow_private_network_urls=_parse_bool(os.getenv("ALLOW_PRIVATE_NETWORK_URLS"), False),
        api_keys=_parse_csv_set(api_keys_raw),
        data_dir=data_dir,
        cookies_path=cookies_path,
        elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY", "").strip(),
        elevenlabs_base_url=os.getenv("ELEVENLABS_BASE_URL", "").strip(),
        max_audio_upload_bytes=_parse_int(os.getenv("MAX_AUDIO_UPLOAD_BYTES"), 100 * 1024 * 1024),
        default_tts_voice=os.getenv("DEFAULT_TTS_VOICE", "auto").strip() or "auto",
        google_client_id=os.getenv("GOOGLE_CLIENT_ID", "").strip(),
        google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
        backend_url=(os.getenv("BACKEND_URL", "http://localhost:8000").strip() or "http://localhost:8000").rstrip("/"),
        gcs_bucket_name=os.getenv("GCS_BUCKET_NAME", "").strip(),
        gcs_clear_on_startup=_parse_bool(os.getenv("GCS_CLEAR_ON_STARTUP"), False),
        gcs_max_general_bytes=_parse_int(os.getenv("GCS_MAX_GENERAL_BYTES"), 100 * 1024 * 1024),
        gcs_max_pdf_bytes=_parse_int(os.getenv("GCS_MAX_PDF_BYTES"), 50 * 1024 * 1024),
        gcs_max_bucket_bytes=_parse_int(os.getenv("GCS_MAX_BUCKET_BYTES"), int(4.5 * 1024 * 1024 * 1024)),
        invite_preset_file=Path(invite_preset_raw) if invite_preset_raw else None,
        managed_skills_dir=Path(skills_dir_raw) if skills_dir_raw else None,
        gateway_base_url=os.getenv("GATEWAY_BASE_URL", "").strip().rstrip("/"),
        mcp_relay_url=os.getenv("MCP_RELAY_URL", "").strip().rstrip("/"),
        utils_base_url=os.getenv("UTILS_BASE_URL", "").strip().rstrip("/"),
        canonical_live_token=os.getenv("CANONICAL_LIVE_TOKEN", "").strip(),
        legacy_live_tokens=_parse_csv_set(os.getenv("LEGACY_LIVE_TOKENS")),
    )


settings = load_settings()
