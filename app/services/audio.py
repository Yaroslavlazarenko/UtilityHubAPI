"""Audio conversion and ElevenLabs real-time speech-to-text helpers."""

from __future__ import annotations

import logging
import subprocess
from typing import Any

from elevenlabs import AudioFormat, CommitStrategy, ElevenLabs, RealtimeAudioOptions

from app.config import settings

logger = logging.getLogger(__name__)

FATAL_STT_ERROR_CODES = frozenset({"quota_exceeded", "insufficient_funds", "auth_error"})
DEFAULT_STT_MODEL = "scribe_v2_realtime"
DEFAULT_SAMPLE_RATE = 16000
FFMPEG_TIMEOUT_SECONDS = 120.0

_default_elevenlabs_client: ElevenLabs | None = None


def get_elevenlabs_client(api_key_override: str | None = None) -> ElevenLabs | None:
    """Return a cached default ElevenLabs client or build one for a per-request key."""
    global _default_elevenlabs_client

    key = (api_key_override or settings.elevenlabs_api_key).strip()
    if not key:
        return None

    base_url = settings.elevenlabs_base_url or None
    if api_key_override and key != settings.elevenlabs_api_key:
        return ElevenLabs(api_key=key, base_url=base_url)

    if _default_elevenlabs_client is None:
        _default_elevenlabs_client = ElevenLabs(api_key=key, base_url=base_url)
    return _default_elevenlabs_client


def format_stt_error(error: Any) -> tuple[str, str | None]:
    """Normalize an ElevenLabs STT error payload into (human_message, code)."""
    if isinstance(error, dict):
        code = error.get("message_type") or error.get("code")
        message = error.get("error") or error.get("message") or str(error)
        return str(message), str(code) if code else None
    return str(error), None


def is_fatal_stt_error(message: str, code: str | None) -> bool:
    """Return True for account/auth/quota errors that should stop client retries."""
    return (code in FATAL_STT_ERROR_CODES) or ("insufficient_funds" in message.lower())


def build_realtime_options(
    model_id: str | None = None,
    *,
    commit_strategy: CommitStrategy = CommitStrategy.MANUAL,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
) -> RealtimeAudioOptions:
    """Construct ElevenLabs RealtimeAudioOptions for PCM 16 kHz mono streaming."""
    kwargs: dict[str, Any] = {
        "model_id": (model_id or DEFAULT_STT_MODEL).strip() or DEFAULT_STT_MODEL,
        "audio_format": AudioFormat.PCM_16000,
        "sample_rate": sample_rate,
        "commit_strategy": commit_strategy,
        "include_timestamps": True,
        "no_verbatim": True,
    }
    if commit_strategy == CommitStrategy.VAD:
        kwargs["vad_silence_threshold_secs"] = 1.5
        kwargs["vad_threshold"] = 0.4
    return RealtimeAudioOptions(**kwargs)


def load_and_convert_audio(
    audio_path: str,
    target_sample_rate: int = DEFAULT_SAMPLE_RATE,
    *,
    timeout: float = FFMPEG_TIMEOUT_SECONDS,
) -> bytes:
    """Load an audio file and convert it to raw signed 16-bit mono PCM via ffmpeg."""
    if str(audio_path).lower().endswith(".pcm"):
        with open(audio_path, "rb") as handle:
            return handle.read()

    command = [
        "ffmpeg",
        "-y",
        "-i",
        audio_path,
        "-ac",
        "1",
        "-ar",
        str(target_sample_rate),
        "-f",
        "s16le",
        "-",
    ]
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"FFmpeg conversion timed out after {timeout:.0f}s") from exc
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg error: {result.stderr.decode('utf-8', errors='replace')}")
    return result.stdout
