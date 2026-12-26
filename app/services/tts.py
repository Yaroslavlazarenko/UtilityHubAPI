"""Edge TTS voice detection, parameter normalization, and cached voice catalog."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Optional

import edge_tts
from edge_tts.exceptions import EdgeTTSException
from fastapi import HTTPException
from langdetect import DetectorFactory, detect
from langdetect.lang_detect_exception import LangDetectException

from app.config import settings

DetectorFactory.seed = 0

logger = logging.getLogger(__name__)

VOICE_CACHE_TTL = 3600.0  # 1 hour

LANGUAGE_VOICE_MAP: dict[str, str] = {
    "ru": "ru-RU-SvetlanaNeural",
    "uk": "uk-UA-PolinaNeural",
    "en": "en-US-EmmaMultilingualNeural",
    "es": "es-ES-ElviraNeural",
    "fr": "fr-FR-DeniseNeural",
    "de": "de-DE-KatjaNeural",
    "it": "it-IT-ElsaNeural",
    "pt": "pt-BR-FranciscaNeural",
    "pl": "pl-PL-ZofiaNeural",
    "tr": "tr-TR-EmelNeural",
    "nl": "nl-NL-FennaNeural",
    "zh-cn": "zh-CN-XiaoxiaoNeural",
    "zh": "zh-CN-XiaoxiaoNeural",
    "zh-tw": "zh-TW-HsiaoChenNeural",
    "ja": "ja-JP-NanamiNeural",
    "ko": "ko-KR-SunHiNeural",
    "ar": "ar-SA-ZariyahNeural",
    "he": "he-IL-HilaNeural",
    "hi": "hi-IN-SwaraNeural",
    "cs": "cs-CZ-VlastaNeural",
    "el": "el-GR-AthinaNeural",
    "sv": "sv-SE-SofieNeural",
    "da": "da-DK-ChristelNeural",
    "fi": "fi-FI-NooraNeural",
    "no": "nb-NO-PernilleNeural",
    "nb": "nb-NO-PernilleNeural",
    "ro": "ro-RO-AlinaNeural",
    "hu": "hu-HU-NoemiNeural",
    "bg": "bg-BG-KalinaNeural",
    "id": "id-ID-GadisNeural",
    "vi": "vi-VN-HoaiMyNeural",
    "th": "th-TH-PremwadeeNeural",
    "sk": "sk-SK-ViktoriaNeural",
    "sr": "sr-RS-SophieNeural",
    "hr": "hr-HR-GabrijelaNeural",
    "sl": "sl-SI-PetraNeural",
    "lt": "lt-LT-OnaNeural",
    "lv": "lv-LV-EveritaNeural",
    "et": "et-EE-AnuNeural",
    "fa": "fa-IR-DilaraNeural",
    "ur": "ur-PK-UzmaNeural",
    "bn": "bn-IN-TanishaaNeural",
    "ta": "ta-IN-PallaviNeural",
    "te": "te-IN-ShrutiNeural",
    "mr": "mr-IN-AarohiNeural",
    "gu": "gu-IN-DhwaniNeural",
    "kn": "kn-IN-SapnaNeural",
    "ml": "ml-IN-SobhanaNeural",
    "ms": "ms-MY-YasminNeural",
    "fil": "fil-PH-BlessicaNeural",
    "tl": "fil-PH-BlessicaNeural",
}

LANGUAGE_NAMES: dict[str, str] = {
    "ru": "Russian (Русский)",
    "uk": "Ukrainian (Українська)",
    "en": "English",
    "es": "Spanish (Español)",
    "de": "German (Deutsch)",
    "fr": "French (Français)",
    "it": "Italian (Italiano)",
    "pl": "Polish (Polski)",
    "zh": "Chinese (中文)",
    "ja": "Japanese (日本語)",
    "ko": "Korean (한국어)",
    "pt": "Portuguese (Português)",
    "tr": "Turkish (Türkçe)",
    "ar": "Arabic (العربية)",
    "he": "Hebrew (עברית)",
    "hi": "Hindi (हिन्दी)",
    "nl": "Dutch (Nederlands)",
    "sv": "Swedish (Svenska)",
    "cs": "Czech (Čeština)",
    "el": "Greek (Ελληνικά)",
    "da": "Danish (Dansk)",
    "fi": "Finnish (Suomi)",
    "no": "Norwegian (Norsk)",
    "nb": "Norwegian Bokmål",
    "ro": "Romanian (Română)",
    "hu": "Hungarian (Magyar)",
    "bg": "Bulgarian (Български)",
    "id": "Indonesian (Bahasa Indonesia)",
    "vi": "Vietnamese (Tiếng Việt)",
    "th": "Thai (ไทย)",
    "sk": "Slovak (Slovenčina)",
    "hr": "Croatian (Hrvatski)",
    "sr": "Serbian (Српски)",
    "sl": "Slovenian (Slovenščina)",
    "lt": "Lithuanian (Lietuvių)",
    "lv": "Latvian (Latviešu)",
    "et": "Estonian (Eesti)",
    "fa": "Persian (فارسی)",
    "ur": "Urdu (اردو)",
    "bn": "Bangla (বাংলা)",
    "ta": "Tamil (தமிழ்)",
    "te": "Telugu (తెలుగు)",
    "mr": "Marathi (मराठी)",
    "ms": "Malay (Bahasa Melayu)",
    "fil": "Filipino (Tagalog)",
    "kk": "Kazakh (Қазақша)",
    "uz": "Uzbek (Oʻzbekcha)",
    "az": "Azerbaijani (Azərbaycanca)",
    "ka": "Georgian (ქართული)",
}

PRIORITY_LANGUAGES = (
    "ru", "uk", "en", "es", "de", "fr", "it", "pl",
    "zh", "ja", "ko", "pt", "tr", "ar", "he", "hi", "nl",
)

_voices_cache: Optional[list[dict[str, Any]]] = None
_voices_cache_timestamp: float = 0.0
_voices_cache_lock = asyncio.Lock()


def detect_voice_for_text(text: str, fallback_voice: str = "en-US-EmmaMultilingualNeural") -> str:
    """Automatically detect language from text and pick an Edge Neural voice."""
    if not text or not text.strip():
        return fallback_voice

    clean_text = text.strip()

    if re.search(r"[\u3040-\u30ff]", clean_text):
        return LANGUAGE_VOICE_MAP.get("ja", fallback_voice)
    if re.search(r"[\uac00-\ud7af]", clean_text):
        return LANGUAGE_VOICE_MAP.get("ko", fallback_voice)
    if re.search(r"[\u4e00-\u9fff]", clean_text):
        return LANGUAGE_VOICE_MAP.get("zh-cn", fallback_voice)
    if re.search(r"[\u0600-\u06ff]", clean_text):
        return LANGUAGE_VOICE_MAP.get("ar", fallback_voice)
    if re.search(r"[\u0590-\u05ff]", clean_text):
        return LANGUAGE_VOICE_MAP.get("he", fallback_voice)

    cyrillic_chars = re.findall(r"[\u0400-\u04ff]", clean_text)
    latin_chars = re.findall(r"[a-zA-Z]", clean_text)

    if len(cyrillic_chars) > len(latin_chars):
        if re.search(r"[іїєґІЇЄҐ]", clean_text):
            return LANGUAGE_VOICE_MAP.get("uk", fallback_voice)
        return LANGUAGE_VOICE_MAP.get("ru", fallback_voice)

    try:
        detected_lang = detect(clean_text).lower()
        if detected_lang in LANGUAGE_VOICE_MAP:
            return LANGUAGE_VOICE_MAP[detected_lang]
        for prefix, voice in LANGUAGE_VOICE_MAP.items():
            if detected_lang.startswith(prefix):
                return voice
    except (LangDetectException, Exception):
        pass

    if latin_chars:
        return LANGUAGE_VOICE_MAP.get("en", fallback_voice)

    return fallback_voice


def resolve_voice(voice: Optional[str], text: str) -> str:
    """Resolve explicit voice name or auto-detect based on text language."""
    target_voice = voice.strip() if voice else ""
    if not target_voice:
        target_voice = settings.default_tts_voice.strip() if settings.default_tts_voice else "auto"
    if target_voice.lower() == "auto":
        return detect_voice_for_text(text)
    return target_voice


def normalize_percent(val: Optional[str | int | float], default: str = "+0%") -> str:
    """Normalize rate/volume strings or numbers to '+X%' or '-X%' format."""
    if val is None:
        return default
    if isinstance(val, (int, float)):
        if 0 < val <= 5.0 and isinstance(val, float) and val != 1.0:
            pct = round((val - 1.0) * 100)
            return f"{pct:+d}%"
        return f"{round(val):+d}%"
    val_str = str(val).strip()
    if not val_str:
        return default
    if val_str.endswith("%"):
        val_str = val_str[:-1].strip()
    try:
        return f"{int(val_str):+d}%"
    except ValueError:
        try:
            num = float(val_str)
            pct = round((num - 1.0) * 100) if 0 < num <= 5.0 else round(num)
            return f"{pct:+d}%"
        except ValueError:
            return val_str if val_str.startswith(("+", "-")) else f"+{val_str}%"


def normalize_pitch(val: Optional[str | int | float], default: str = "+0Hz") -> str:
    """Normalize pitch strings or numbers to '+XHz' or '-XHz' format."""
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return f"{round(val):+d}Hz"
    val_str = str(val).strip()
    if not val_str:
        return default
    if val_str.lower().endswith("hz"):
        val_str = val_str[:-2].strip()
    try:
        return f"{int(val_str):+d}Hz"
    except ValueError:
        try:
            return f"{round(float(val_str)):+d}Hz"
        except ValueError:
            return val_str if val_str.startswith(("+", "-")) else f"+{val_str}Hz"


async def get_cached_voices() -> list[dict[str, Any]]:
    """Retrieve and cache the available voices from Microsoft Edge TTS."""
    global _voices_cache, _voices_cache_timestamp

    now = time.time()
    if _voices_cache is not None and (now - _voices_cache_timestamp) < VOICE_CACHE_TTL:
        return _voices_cache

    async with _voices_cache_lock:
        now = time.time()
        if _voices_cache is not None and (now - _voices_cache_timestamp) < VOICE_CACHE_TTL:
            return _voices_cache

        try:
            raw_voices = await edge_tts.list_voices()
            formatted_voices = [
                {
                    "name": v.get("Name", ""),
                    "short_name": v.get("ShortName", ""),
                    "gender": v.get("Gender", ""),
                    "locale": v.get("Locale", ""),
                    "locale_name": v.get("LocaleName", ""),
                    "friendly_name": v.get("FriendlyName", ""),
                    "suggested_codec": v.get("SuggestedCodec", "audio-24khz-48kbitrate-mono-mp3"),
                    "status": v.get("Status", "GA"),
                    "personalities": v.get("VoiceTag", {}).get("VoicePersonalities", []),
                    "categories": v.get("VoiceTag", {}).get("ContentCategories", []),
                }
                for v in raw_voices
            ]
            _voices_cache = formatted_voices
            _voices_cache_timestamp = now
            return _voices_cache
        except Exception as exc:
            logger.error("Failed to fetch Edge TTS voice list: %s", exc)
            if _voices_cache is not None:
                return _voices_cache
            raise HTTPException(status_code=502, detail=f"Failed to fetch voices list: {exc}") from exc


def build_communicator(
    *,
    text: str,
    voice: Optional[str],
    rate: Optional[str],
    volume: Optional[str],
    pitch: Optional[str],
) -> tuple[edge_tts.Communicate, str]:
    """Validate text and build an edge_tts.Communicate instance plus selected voice name."""
    clean_text = text.strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail="Text cannot be empty.")

    selected_voice = resolve_voice(voice, clean_text)
    norm_rate = normalize_percent(rate, "+0%")
    norm_volume = normalize_percent(volume, "+0%")
    norm_pitch = normalize_pitch(pitch, "+0Hz")

    try:
        communicate = edge_tts.Communicate(
            text=clean_text,
            voice=selected_voice,
            rate=norm_rate,
            volume=norm_volume,
            pitch=norm_pitch,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid TTS parameters: {exc}") from exc

    return communicate, selected_voice


async def stream_audio(communicate: edge_tts.Communicate):
    """Yield MP3 audio chunks from an Edge TTS stream."""
    try:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                yield chunk["data"]
    except EdgeTTSException as exc:
        logger.error("EdgeTTS streaming error: %s", exc)
        raise
    except Exception as exc:
        logger.error("Unexpected TTS streaming error: %s", exc)
        raise


def filter_voices(
    voices: list[dict[str, Any]],
    *,
    locale: Optional[str] = None,
    gender: Optional[str] = None,
    search: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Filter voices by locale prefix, gender, or free-text search."""
    result = voices
    if locale:
        loc = locale.lower()
        result = [
            v
            for v in result
            if v["locale"].lower() == loc or v["locale"].lower().startswith(f"{loc}-") or v["locale"].lower().startswith(loc)
        ]
    if gender:
        gen = gender.lower()
        result = [v for v in result if v["gender"].lower() == gen]
    if search:
        term = search.lower()
        result = [
            v
            for v in result
            if term in v["name"].lower()
            or term in v["short_name"].lower()
            or term in v["locale"].lower()
            or term in v["locale_name"].lower()
            or term in v["friendly_name"].lower()
        ]
    return result


def aggregate_languages(voices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group available voices by base ISO language code."""
    lang_map: dict[str, dict[str, Any]] = {}
    for voice in voices:
        loc = voice.get("locale", "")
        lang_code = loc.split("-")[0].lower()
        if not lang_code:
            continue
        if lang_code not in lang_map:
            lang_name = LANGUAGE_NAMES.get(
                lang_code,
                voice.get("locale_name", "").split("(")[0].strip() or lang_code.upper(),
            )
            lang_map[lang_code] = {
                "code": lang_code,
                "name": lang_name,
                "voice_count": 0,
                "locales": [],
            }
        lang_map[lang_code]["voice_count"] += 1
        if loc not in lang_map[lang_code]["locales"]:
            lang_map[lang_code]["locales"].append(loc)

    result: list[dict[str, Any]] = [
        {
            "code": "auto",
            "name": "Auto (Detect from text)",
            "description": "Automatically select voice based on language",
            "voice_count": len(voices),
            "locales": [],
        }
    ]

    for code in PRIORITY_LANGUAGES:
        if code in lang_map:
            info = lang_map.pop(code)
            info["description"] = f"{len(info['locales'])} locale(s), {info['voice_count']} voice(s)"
            result.append(info)

    for _, info in sorted(lang_map.items(), key=lambda item: item[1]["name"]):
        info["description"] = f"{len(info['locales'])} locale(s), {info['voice_count']} voice(s)"
        result.append(info)

    return result
