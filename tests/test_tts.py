from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.main import app
from app.services import tts as tts_service
from app.services.tts import (
    detect_voice_for_text,
    normalize_percent,
    normalize_pitch,
    resolve_voice,
)

TEST_API_KEY = next(iter(settings.api_keys))

FAKE_VOICES = [
    {
        "Name": "Microsoft Server Speech Text to Speech Voice (ru-RU, SvetlanaNeural)",
        "ShortName": "ru-RU-SvetlanaNeural",
        "Gender": "Female",
        "Locale": "ru-RU",
        "LocaleName": "Russian (Russia)",
        "FriendlyName": "Microsoft Svetlana Online",
        "SuggestedCodec": "audio-24khz-48kbitrate-mono-mp3",
        "Status": "GA",
        "VoiceTag": {"VoicePersonalities": ["Friendly"], "ContentCategories": ["General"]},
    },
    {
        "Name": "Microsoft Server Speech Text to Speech Voice (en-US, JennyNeural)",
        "ShortName": "en-US-JennyNeural",
        "Gender": "Female",
        "Locale": "en-US",
        "LocaleName": "English (United States)",
        "FriendlyName": "Microsoft Jenny Online",
        "SuggestedCodec": "audio-24khz-48kbitrate-mono-mp3",
        "Status": "GA",
        "VoiceTag": {"VoicePersonalities": ["Friendly"], "ContentCategories": ["General"]},
    },
]


class _FakeCommunicate:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def stream(self):
        yield {"type": "audio", "data": b"ID3fake-mp3-bytes"}


def test_language_detection():
    assert detect_voice_for_text("Привет, как дела?") == "ru-RU-SvetlanaNeural"
    assert detect_voice_for_text("Привіт, як справи?") == "uk-UA-PolinaNeural"
    assert detect_voice_for_text("Hello, how are you today?") == "en-US-EmmaMultilingualNeural"
    assert detect_voice_for_text("Bonjour tout le monde!") == "fr-FR-DeniseNeural"
    assert detect_voice_for_text("Guten Tag, wie geht es Ihnen?") == "de-DE-KatjaNeural"
    assert detect_voice_for_text("Hola amigo, ¿cómo estás?") == "es-ES-ElviraNeural"
    assert detect_voice_for_text("こんにちは世界") == "ja-JP-NanamiNeural"


def test_resolve_voice():
    assert resolve_voice("en-US-JennyNeural", "Привет") == "en-US-JennyNeural"
    assert resolve_voice("auto", "Привет") == "ru-RU-SvetlanaNeural"
    assert resolve_voice("auto", "Hello world") == "en-US-EmmaMultilingualNeural"
    assert resolve_voice(None, "Hello world") == "en-US-EmmaMultilingualNeural"
    assert resolve_voice("", "Привет") == "ru-RU-SvetlanaNeural"


def test_normalize_percent():
    assert normalize_percent(None) == "+0%"
    assert normalize_percent("+20%") == "+20%"
    assert normalize_percent("-15%") == "-15%"
    assert normalize_percent("25%") == "+25%"
    assert normalize_percent(20) == "+20%"
    assert normalize_percent(-10) == "-10%"
    assert normalize_percent(1.2) == "+20%"
    assert normalize_percent(0.8) == "-20%"


def test_normalize_pitch():
    assert normalize_pitch(None) == "+0Hz"
    assert normalize_pitch("+5Hz") == "+5Hz"
    assert normalize_pitch("-10Hz") == "-10Hz"
    assert normalize_pitch("5hz") == "+5Hz"
    assert normalize_pitch(10) == "+10Hz"
    assert normalize_pitch(-5) == "-5Hz"


@pytest.mark.asyncio
async def test_tts_unauthorized():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/tts/voices")).status_code == 403
        assert (await client.get("/tts/voices", headers={"X-API-Key": "wrong-key"})).status_code == 403


@pytest.mark.asyncio
async def test_tts_voices_and_languages():
    tts_service._voices_cache = None
    tts_service._voices_cache_timestamp = 0.0

    with patch("app.services.tts.edge_tts.list_voices", new=AsyncMock(return_value=FAKE_VOICES)):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/tts/voices", headers={"X-API-Key": TEST_API_KEY})
            assert res.status_code == 200
            assert res.json()["total"] == 2

            res_ru = await client.get("/tts/voices?locale=ru", headers={"X-API-Key": TEST_API_KEY})
            assert res_ru.status_code == 200
            assert res_ru.json()["total"] == 1
            assert res_ru.json()["voices"][0]["short_name"] == "ru-RU-SvetlanaNeural"

            res_query = await client.get(f"/tts/voices?locale=en&api_key={TEST_API_KEY}")
            assert res_query.status_code == 200
            assert res_query.json()["total"] == 1

            res_lang = await client.get("/tts/languages", headers={"X-API-Key": TEST_API_KEY})
            assert res_lang.status_code == 200
            codes = {item["code"] for item in res_lang.json()["languages"]}
            assert {"auto", "ru", "en"}.issubset(codes)


@pytest.mark.asyncio
async def test_tts_synthesize_post_get_and_auto():
    with patch("app.services.tts.edge_tts.Communicate", _FakeCommunicate):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res_post = await client.post(
                "/tts",
                json={"text": "Привет, это тестовый синтез речи.", "rate": "+10%"},
                headers={"X-API-Key": TEST_API_KEY},
            )
            assert res_post.status_code == 200
            assert res_post.headers["content-type"] == "audio/mpeg"
            assert res_post.headers["x-selected-voice"] == "ru-RU-SvetlanaNeural"
            assert res_post.content == b"ID3fake-mp3-bytes"

            res_get = await client.get(
                "/tts",
                params={"text": "Hello world", "voice": "en-US-JennyNeural"},
                headers={"X-API-Key": TEST_API_KEY},
            )
            assert res_get.status_code == 200
            assert res_get.headers["x-selected-voice"] == "en-US-JennyNeural"
            assert res_get.content == b"ID3fake-mp3-bytes"

            res_auto = await client.post(
                "/tts",
                json={"text": "Hello! Automatic language detection is working great.", "voice": "auto"},
                headers={"X-API-Key": TEST_API_KEY},
            )
            assert res_auto.status_code == 200
            assert res_auto.headers["x-selected-voice"] == "en-US-EmmaMultilingualNeural"


@pytest.mark.asyncio
async def test_tts_empty_text():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/tts", json={"text": "   "}, headers={"X-API-Key": TEST_API_KEY})
        assert res.status_code == 400
