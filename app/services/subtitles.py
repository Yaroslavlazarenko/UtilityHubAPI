"""YouTube and video subtitle extraction service powered by yt-dlp with timedtext fallback."""

from __future__ import annotations

import asyncio
import http.cookiejar
import logging
import os
import shutil
from pathlib import Path
from typing import Any

import httpx
import yt_dlp
from fastapi import HTTPException

from app.config import settings
from app.utils.url_safety import UnsafeURLError, validate_remote_url

logger = logging.getLogger(__name__)

PREFERRED_ORIG_LANGS = ("en", "ru", "uk", "de", "es", "fr")
SUBTITLE_EXTS = (".vtt", ".srt", ".ass", ".json3", ".srv1", ".ttml")
PREFERRED_FALLBACK_EXTS = ("vtt", "srv1", "json3", "ttml")
BOT_CHECK_MARKERS = (
    "sign in to confirm",
    "confirm you’re not a bot",
    "confirm you're not a bot",
)
DEFAULT_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class _YdlLogCollector:
    """Capture yt-dlp warnings/errors so bot-checks can be distinguished from missing captions."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def debug(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        self.warnings.append(str(msg))

    def error(self, msg: str) -> None:
        self.errors.append(str(msg))

    @property
    def saw_bot_check(self) -> bool:
        combined = " ".join(self.warnings + self.errors).lower()
        return any(marker in combined for marker in BOT_CHECK_MARKERS)


def _base_ydl_opts(
    *,
    player_clients: str = "tv,web",
    cookiefile: str | None = None,
    log_collector: _YdlLogCollector | None = None,
) -> dict[str, Any]:
    """Build shared yt-dlp options."""
    from yt_dlp.networking.impersonate import ImpersonateTarget

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "ignore_no_formats_error": True,
        "impersonate": ImpersonateTarget.from_str("chrome"),
        "extractor_args": {"youtube": [f"player_client={player_clients}"]},
        "live_from_start": False,
        "socket_timeout": 30,
    }
    if cookiefile:
        opts["cookiefile"] = cookiefile
    if log_collector is not None:
        opts["logger"] = log_collector
    return opts


def copy_cookies_if_present(temp_dir: str, cookies_path: Path | None = None) -> str | None:
    """Copy cookies.txt into a per-request temp dir so concurrent yt-dlp runs don't race on writes."""
    src = cookies_path or settings.cookies_path
    if src.is_file() and src.stat().st_size > 0:
        dst = os.path.join(temp_dir, "cookies.txt")
        shutil.copy2(src, dst)
        return dst
    return None


def extract_info_sync(url: str, cookiefile: str | None = None) -> tuple[dict[str, Any], str, bool]:
    """Extract video metadata, trying fallback YouTube player clients if blocked."""
    has_cookies = bool(cookiefile and os.path.isfile(cookiefile))
    if has_cookies:
        attempts: list[tuple[str, str | None]] = [
            ("tv,web", cookiefile),
            ("web,mweb", cookiefile),
            ("android_vr", None),
        ]
    else:
        attempts = [
            ("android_vr", None),
            ("tv,web", None),
            ("web,mweb", None),
        ]

    last_exc: Exception | None = None
    last_info: dict[str, Any] | None = None
    saw_bot_check = False
    chosen_clients = attempts[0][0]

    for clients, cfile in attempts:
        collector = _YdlLogCollector()
        opts = _base_ydl_opts(player_clients=clients, cookiefile=cfile, log_collector=collector)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if not info:
                continue
            last_info = info
            chosen_clients = clients
            if collector.saw_bot_check:
                saw_bot_check = True
            has_subs = bool(info.get("subtitles") or info.get("automatic_captions"))
            if has_subs or not collector.saw_bot_check:
                return info, chosen_clients, collector.saw_bot_check
        except Exception as exc:
            last_exc = exc
            if collector.saw_bot_check:
                saw_bot_check = True
            logger.warning("yt-dlp extract_info failed for client=%s: %s", clients, exc)

    if last_info is not None:
        return last_info, chosen_clients, saw_bot_check
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("yt-dlp returned empty video info")


def check_is_live(info: dict[str, Any]) -> None:
    """Reject active live streams because YouTube exposes captions only after broadcast ends."""
    if info.get("is_live"):
        raise HTTPException(
            status_code=400,
            detail="This is an active live stream — subtitles will be available after the broadcast ends.",
        )


def _pick_preferred_key(keys: list[str], video_lang: str | None = None) -> str | None:
    if not keys:
        return None
    if video_lang:
        base_video_lang = video_lang.split("-")[0]
        for key in keys:
            if key == video_lang or key.split("-")[0] == base_video_lang:
                return key
    for pref in PREFERRED_ORIG_LANGS:
        for key in keys:
            if key == pref or key.split("-")[0] == pref:
                return key
    return keys[0]


def resolve_orig_langs(info: dict[str, Any]) -> list[str]:
    """Choose the best ordered list of subtitle track keys when lang='orig'."""
    auto_subs = info.get("automatic_captions", {}) or {}
    manual_subs = info.get("subtitles", {}) or {}
    video_lang = info.get("language")

    orig_keys = [key for key in auto_subs if "-orig" in key]
    if orig_keys:
        orig_lang_key = _pick_preferred_key(orig_keys, video_lang)
        assert orig_lang_key is not None
        base_lang = orig_lang_key.split("-")[0]
        langs = [orig_lang_key]
        if base_lang in auto_subs or base_lang in manual_subs:
            langs.append(base_lang)
        return langs

    if manual_subs:
        picked = _pick_preferred_key(list(manual_subs.keys()), video_lang)
        if picked:
            return [picked]

    if auto_subs:
        picked = _pick_preferred_key(list(auto_subs.keys()), video_lang)
        if picked:
            return [picked]

    raise HTTPException(status_code=404, detail="No subtitles found for this video.")


def download_subs_sync(
    url: str,
    langs_list: list[str],
    temp_dir: str,
    *,
    player_clients: str = "tv,web",
    cookiefile: str | None = None,
) -> None:
    """Download subtitle files synchronously via yt-dlp."""
    opts = _base_ydl_opts(player_clients=player_clients, cookiefile=cookiefile)
    opts.update(
        {
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": langs_list,
            "subtitlesformat": "srt/vtt/best",
            "outtmpl": os.path.join(temp_dir, "%(id)s.%(ext)s"),
        }
    )
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])


def pick_downloaded_sub_file(files: list[str], langs_list: list[str]) -> str | None:
    """Return the downloaded subtitle filename matching the preferred language order."""
    sub_files = [name for name in files if name.endswith(SUBTITLE_EXTS)]
    if not sub_files:
        return None
    for lang_code in langs_list:
        for name in sub_files:
            if f".{lang_code}." in name:
                return name
    return sorted(sub_files)[0]


def load_cookies_dict(cookiefile: str | None) -> dict[str, str]:
    """Load YouTube/Google cookies from a Netscape cookies.txt file into a dict."""
    if not cookiefile or not os.path.isfile(cookiefile):
        return {}
    jar = http.cookiejar.MozillaCookieJar(cookiefile)
    try:
        jar.load(ignore_discard=True, ignore_expires=True)
        return {
            cookie.name: cookie.value
            for cookie in jar
            if "youtube.com" in cookie.domain or "google.com" in cookie.domain
        }
    except Exception:
        return {}


async def fetch_timedtext_fallback(
    http_client: httpx.AsyncClient,
    info: dict[str, Any],
    langs_list: list[str],
    temp_dir: str,
    cookiefile: str | None,
) -> str | None:
    """Fetch subtitle tracks directly from caption URLs when yt-dlp download fails."""
    auto_subs = info.get("automatic_captions", {}) or {}
    manual_subs = info.get("subtitles", {}) or {}
    cookies_dict = load_cookies_dict(cookiefile)
    headers = {
        "User-Agent": DEFAULT_BROWSER_USER_AGENT,
        "Referer": "https://www.youtube.com/",
    }
    if cookies_dict:
        headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies_dict.items())

    for target_lang in langs_list:
        formats = auto_subs.get(target_lang) or manual_subs.get(target_lang) or []
        ordered_formats = sorted(
            formats,
            key=lambda fmt: PREFERRED_FALLBACK_EXTS.index(fmt.get("ext"))
            if fmt.get("ext") in PREFERRED_FALLBACK_EXTS
            else 99,
        )
        for fmt in ordered_formats:
            sub_url = fmt.get("url")
            if not sub_url:
                continue
            try:
                validate_remote_url(sub_url, allow_private=settings.allow_private_network_urls)
                sub_resp = await http_client.get(
                    sub_url,
                    headers=headers,
                    timeout=30.0,
                    follow_redirects=True,
                )
                if sub_resp.status_code == 200 and sub_resp.text.strip():
                    ext = fmt.get("ext") or ("vtt" if "WEBVTT" in sub_resp.text else "srv1")
                    if f".{ext}" not in SUBTITLE_EXTS:
                        ext = "vtt" if "WEBVTT" in sub_resp.text else "srv1"
                    fallback_path = os.path.join(temp_dir, f"subs.{target_lang}.{ext}")
                    with open(fallback_path, "w", encoding="utf-8") as handle:
                        handle.write(sub_resp.text)
                    return os.path.basename(fallback_path)
            except UnsafeURLError as exc:
                logger.warning("Skipping unsafe caption URL: %s", exc)
            except Exception as exc:
                logger.warning("Direct timedtext fetch error (%s): %s", fmt.get("ext"), exc)
    return None


async def extract_info(url: str, cookiefile: str | None) -> tuple[dict[str, Any], str, bool]:
    """Async wrapper around extract_info_sync."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, extract_info_sync, url, cookiefile)


async def download_subs(
    url: str,
    langs_list: list[str],
    temp_dir: str,
    *,
    player_clients: str,
    cookiefile: str | None,
) -> None:
    """Async wrapper around download_subs_sync."""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(
        None,
        lambda: download_subs_sync(
            url,
            langs_list,
            temp_dir,
            player_clients=player_clients,
            cookiefile=cookiefile,
        ),
    )
