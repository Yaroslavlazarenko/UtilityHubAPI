import subprocess
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import settings
from app.main import app
from app.routers.audio import _sanitize_audio_suffix
from app.services.audio import format_stt_error, is_fatal_stt_error, load_and_convert_audio

TEST_API_KEY = next(iter(settings.api_keys))


def test_format_stt_error_and_fatal_detection():
    msg, code = format_stt_error({"message_type": "quota_exceeded", "error": "Limit reached"})
    assert msg == "Limit reached"
    assert code == "quota_exceeded"
    assert is_fatal_stt_error(msg, code) is True

    msg2, code2 = format_stt_error({"code": "transient", "message": "Try again"})
    assert msg2 == "Try again"
    assert code2 == "transient"
    assert is_fatal_stt_error(msg2, code2) is False

    msg3, code3 = format_stt_error("plain insufficient_funds error")
    assert msg3 == "plain insufficient_funds error" or msg3
    assert code3 is None
    assert is_fatal_stt_error(msg3, code3) is True


def test_sanitize_audio_suffix_allowlist():
    assert _sanitize_audio_suffix("clip.WAV") == ".wav"
    assert _sanitize_audio_suffix("voice.mp3") == ".mp3"
    assert _sanitize_audio_suffix("evil.foo;rm") == ".webm"
    assert _sanitize_audio_suffix("noext") == ".webm"
    assert _sanitize_audio_suffix(None) == ".webm"


def test_load_and_convert_audio_timeout_raises_runtime_error():
    with patch(
        "app.services.audio.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd=["ffmpeg"], timeout=5.0),
    ):
        with pytest.raises(RuntimeError, match="timed out"):
            load_and_convert_audio("input.webm", timeout=5.0)


def test_ws_transcribe_unauthorized():
    client = TestClient(app)
    with client.websocket_connect("/ws/transcribe?api_key=wrong-key") as ws:
        msg = ws.receive_json()
        assert msg == {"type": "error", "error": "Unauthorized"}
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008


def test_ws_transcribe_missing_key():
    client = TestClient(app)
    with client.websocket_connect("/ws/transcribe") as ws:
        msg = ws.receive_json()
        assert msg == {"type": "error", "error": "Unauthorized"}
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1008


def test_ws_transcribe_header_auth_without_elevenlabs_key():
    if settings.elevenlabs_api_key:
        pytest.skip("ELEVENLABS_API_KEY is configured; skipping unconfigured test")

    client = TestClient(app)
    with client.websocket_connect("/ws/transcribe", headers={"X-API-Key": TEST_API_KEY}) as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error"
        assert "ELEVENLABS_API_KEY" in msg["error"]
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 1011


@pytest.mark.asyncio
async def test_transcribe_file_unauthorized():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        files = {"file": ("test.wav", b"RIFF....", "audio/wav")}
        response = await client.post("/transcribe", files=files, headers={"X-API-Key": "wrong-key"})
        assert response.status_code == 403


@pytest.mark.asyncio
async def test_transcribe_file_unconfigured_returns_500():
    if settings.elevenlabs_api_key:
        pytest.skip("ELEVENLABS_API_KEY is configured; skipping unconfigured test")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        files = {"file": ("test.wav", b"RIFF....", "audio/wav")}
        response = await client.post("/transcribe", files=files, headers={"X-API-Key": TEST_API_KEY})
        assert response.status_code == 500
        assert "ELEVENLABS_API_KEY" in response.json()["detail"]


def test_ws_transcribe_flow_live():
    if not settings.elevenlabs_api_key:
        pytest.skip("ELEVENLABS_API_KEY not set")

    client = TestClient(app)
    with client.websocket_connect(f"/ws/transcribe?api_key={TEST_API_KEY}") as ws:
        msg = ws.receive_json()
        assert msg.get("type") == "session_started"
        ws.send_bytes(b"\x00" * 32000)
        ws.send_json({"action": "commit"})
        ws.send_json({"action": "stop"})


@pytest.mark.asyncio
async def test_transcribe_file_success_live():
    if not settings.elevenlabs_api_key:
        pytest.skip("ELEVENLABS_API_KEY not set")

    proc = subprocess.Popen(
        [
            "ffmpeg",
            "-f", "lavfi",
            "-i", "flite=text='short test file'",
            "-ar", "16000",
            "-ac", "1",
            "-f", "s16le",
            "-",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    audio_data, _ = proc.communicate()

    wav_proc = subprocess.Popen(
        ["ffmpeg", "-f", "s16le", "-ar", "16000", "-ac", "1", "-i", "-", "-f", "wav", "-"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    wav_data, _ = wav_proc.communicate(input=audio_data)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        files = {"file": ("test.wav", wav_data, "audio/wav")}
        response = await client.post("/transcribe", files=files, headers={"X-API-Key": TEST_API_KEY})
        assert response.status_code == 200
        assert "data:" in response.text
