"""Edge TTS (Text-to-Speech) endpoints using Microsoft Edge Neural voices."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from app.schemas.tts import TTSRequest
from app.security import verify_api_key
from app.services.tts import (
    aggregate_languages,
    build_communicator,
    filter_voices,
    get_cached_voices,
    stream_audio,
)

router = APIRouter(prefix="/tts", tags=["Text-to-Speech (TTS)"])


def _streaming_audio_response(
    *,
    text: str,
    voice: Optional[str],
    rate: Optional[str],
    volume: Optional[str],
    pitch: Optional[str],
    download: bool,
) -> StreamingResponse:
    communicate, selected_voice = build_communicator(
        text=text,
        voice=voice,
        rate=rate,
        volume=volume,
        pitch=pitch,
    )
    disposition = "attachment" if download else "inline"
    headers = {
        "Content-Disposition": f'{disposition}; filename="speech.mp3"',
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-cache",
        "X-Selected-Voice": selected_voice,
    }
    return StreamingResponse(stream_audio(communicate), media_type="audio/mpeg", headers=headers)


@router.post("", summary="Synthesize speech from text (POST)")
async def synthesize_speech_post(req: TTSRequest, api_key: str = Depends(verify_api_key)):
    """Synthesize text into an MP3 audio stream with optional language auto-detection."""
    return _streaming_audio_response(
        text=req.text,
        voice=req.voice,
        rate=req.rate,
        volume=req.volume,
        pitch=req.pitch,
        download=bool(req.download),
    )


@router.get("", summary="Synthesize speech from text (GET)")
async def synthesize_speech_get(
    text: str = Query(..., min_length=1, max_length=50000, description="Text to synthesize"),
    voice: Optional[str] = Query(None, description="Voice name or 'auto' for automatic language detection"),
    rate: Optional[str] = Query("+0%", description="Speech rate adjustment (e.g. '+20%', '-10%')"),
    volume: Optional[str] = Query("+0%", description="Volume adjustment (e.g. '+10%', '-20%')"),
    pitch: Optional[str] = Query("+0Hz", description="Pitch adjustment (e.g. '+5Hz', '-5Hz')"),
    download: bool = Query(False, description="Whether to trigger file download in browser"),
    api_key: str = Depends(verify_api_key),
):
    """Synthesize text into an MP3 audio stream via query params for direct audio-tag playback."""
    return _streaming_audio_response(
        text=text,
        voice=voice,
        rate=rate,
        volume=volume,
        pitch=pitch,
        download=download,
    )


@router.get("/voices", summary="List available Edge TTS voices")
async def list_voices(
    locale: Optional[str] = Query(None, description="Filter by locale or language prefix (e.g. 'ru', 'en', 'uk')"),
    gender: Optional[str] = Query(None, description="Filter by gender ('Female' or 'Male')"),
    search: Optional[str] = Query(None, description="Search keyword across name, locale, friendly name"),
    api_key: str = Depends(verify_api_key),
):
    """List available Edge Neural voices with optional filtering."""
    voices = filter_voices(await get_cached_voices(), locale=locale, gender=gender, search=search)
    return {"total": len(voices), "voices": voices}


@router.get("/languages", summary="List available TTS languages")
async def list_languages(api_key: str = Depends(verify_api_key)):
    """List languages aggregated from the Microsoft Edge TTS voice catalog."""
    languages = aggregate_languages(await get_cached_voices())
    return {"total": len(languages), "languages": languages}
