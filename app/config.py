"""Application configuration loaded from environment variables and optional .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(env_path: Path) -> None:
    """Populate os.environ from a simple KEY=VALUE .env file without overriding existing vars."""
    if not env_path.is_file():
        return
    with open(env_path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value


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


_load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    """Immutable application settings derived from environment variables."""

    # Server
    port: int = 8000
    cors_origins: tuple[str, ...] = ("*",)
    allow_private_network_urls: bool = False
    enable_auto_update: bool = True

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
    gcs_clear_on_startup: bool = True
    gcs_max_general_bytes: int = 100 * 1024 * 1024  # 100 MB
    gcs_max_pdf_bytes: int = 50 * 1024 * 1024  # 50 MB
    gcs_max_bucket_bytes: int = int(4.5 * 1024 * 1024 * 1024)  # 4.5 GB

    # Configuration sharing & live invites (all optional / operator-configured)
    invite_preset_file: Path | None = None
    managed_skills_dir: Path | None = None
    default_service_key: str = ""
    gateway_base_url: str = ""
    mcp_relay_url: str = ""
    utils_base_url: str = ""
    exa_api_key: str = ""
    exa_mcp_url: str = ""
    e2b_api_key: str = ""
    e2b_mcp_url: str = ""
    search_mcp_url: str = ""
    invite_provider_name: str = "default"
    invite_default_models: str = ""
    invite_selected_model_id: str = ""
    invite_title_model_id: str = ""
    invite_alt_model_id: str = ""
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
        enable_auto_update=_parse_bool(os.getenv("ENABLE_AUTO_UPDATE"), True),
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
        gcs_clear_on_startup=_parse_bool(os.getenv("GCS_CLEAR_ON_STARTUP"), True),
        gcs_max_general_bytes=_parse_int(os.getenv("GCS_MAX_GENERAL_BYTES"), 100 * 1024 * 1024),
        gcs_max_pdf_bytes=_parse_int(os.getenv("GCS_MAX_PDF_BYTES"), 50 * 1024 * 1024),
        gcs_max_bucket_bytes=_parse_int(os.getenv("GCS_MAX_BUCKET_BYTES"), int(4.5 * 1024 * 1024 * 1024)),
        invite_preset_file=Path(invite_preset_raw) if invite_preset_raw else None,
        managed_skills_dir=Path(skills_dir_raw) if skills_dir_raw else None,
        default_service_key=os.getenv("DEFAULT_SERVICE_KEY", "").strip(),
        gateway_base_url=os.getenv("GATEWAY_BASE_URL", "").strip().rstrip("/"),
        mcp_relay_url=os.getenv("MCP_RELAY_URL", "").strip().rstrip("/"),
        utils_base_url=os.getenv("UTILS_BASE_URL", "").strip().rstrip("/"),
        exa_api_key=os.getenv("EXA_API_KEY", "").strip(),
        exa_mcp_url=os.getenv("EXA_MCP_URL", "").strip(),
        e2b_api_key=os.getenv("E2B_API_KEY", "").strip(),
        e2b_mcp_url=os.getenv("E2B_MCP_URL", "").strip(),
        search_mcp_url=os.getenv("SEARCH_MCP_URL", "").strip(),
        invite_provider_name=os.getenv("INVITE_PROVIDER_NAME", "default").strip() or "default",
        invite_default_models=os.getenv("INVITE_DEFAULT_MODELS", "").strip(),
        invite_selected_model_id=os.getenv("INVITE_SELECTED_MODEL_ID", "").strip(),
        invite_title_model_id=os.getenv("INVITE_TITLE_MODEL_ID", "").strip(),
        invite_alt_model_id=os.getenv("INVITE_ALT_MODEL_ID", "").strip(),
        canonical_live_token=os.getenv("CANONICAL_LIVE_TOKEN", "").strip(),
        legacy_live_tokens=_parse_csv_set(os.getenv("LEGACY_LIVE_TOKENS")),
    )


settings = load_settings()
