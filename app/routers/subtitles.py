"""Subtitle listing and download endpoints."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import FileResponse

from app.config import settings
from app.dependencies import get_http_client
from app.security import verify_api_key
from app.services.subtitles import (
    check_is_live,
    copy_cookies_if_present,
    download_subs,
    extract_info,
    fetch_timedtext_fallback,
    pick_downloaded_sub_file,
    resolve_orig_langs,
)
from app.utils.text import clean_subtitles_to_text, cleanup_temp_dir, format_languages
from app.utils.url_safety import UnsafeURLError, validate_remote_url

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Subtitles"])

_SCHEMELESS_HOST_RE = re.compile(r"^(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}(?::\d+)?(?:[/?#]|$)")


def _normalize_video_url(url: str) -> str:
    cleaned = (url or "").strip()
    if cleaned.startswith("//"):
        return f"https:{cleaned}"
    if "://" not in cleaned and _SCHEMELESS_HOST_RE.match(cleaned):
        return f"https://{cleaned}"
    return cleaned


def _validate_video_url(url: str) -> str:
    normalized = _normalize_video_url(url)
    try:
        return validate_remote_url(normalized, allow_private=settings.allow_private_network_urls)
    except UnsafeURLError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/list-subtitles")
async def list_subtitles(url: str, api_key: str = Depends(verify_api_key)):
    """Return available subtitle languages for a given video URL."""
    safe_url = _validate_video_url(url)
    temp_dir = tempfile.mkdtemp()
    try:
        cookiefile = copy_cookies_if_present(temp_dir)
        try:
            info, _, saw_bot_check = await extract_info(safe_url, cookiefile)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        check_is_live(info)

        manual = info.get("subtitles", {}) or {}
        auto = info.get("automatic_captions", {}) or {}
        if not manual and not auto and saw_bot_check:
            raise HTTPException(
                status_code=502,
                detail="YouTube blocked subtitle listing (bot verification required; cookies.txt may need updating).",
            )

        return {
            "manual_subtitles": format_languages(manual),
            "automatic_captions": format_languages(auto),
        }
    finally:
        cleanup_temp_dir(temp_dir)


@router.get("/get-subtitles")
async def get_subtitles(
    url: str,
    background_tasks: BackgroundTasks,
    lang: str = "orig",
    api_key: str = Depends(verify_api_key),
    http_client: httpx.AsyncClient = Depends(get_http_client),
):
    """Download subtitles for a video and return them as cleaned plain text."""
    safe_url = _validate_video_url(url)
    temp_dir = tempfile.mkdtemp()
    transferred_to_response = False
    try:
        cookiefile = copy_cookies_if_present(temp_dir)

        try:
            info, player_clients, saw_bot_check = await extract_info(safe_url, cookiefile)
        except Exception as exc:
            logger.exception("Failed to extract info")
            raise HTTPException(status_code=400, detail=f"Failed to fetch video info: {exc!r}") from exc

        check_is_live(info)

        if not info.get("subtitles") and not info.get("automatic_captions") and saw_bot_check:
            raise HTTPException(
                status_code=502,
                detail="YouTube blocked subtitle extraction (bot verification required; cookies.txt may need updating).",
            )

        if lang == "orig":
            langs_list = resolve_orig_langs(info)
        else:
            langs_list = [part.strip() for part in lang.split(",") if part.strip()]
            if not langs_list:
                raise HTTPException(status_code=400, detail="Subtitle language cannot be empty.")

        try:
            await download_subs(
                safe_url,
                langs_list,
                temp_dir,
                player_clients=player_clients,
                cookiefile=cookiefile if player_clients != "android_vr" else None,
            )
        except Exception as exc:
            logger.warning(
                "Initial subtitle download failed for %s: %s. Trying direct timedtext fallback...",
                langs_list,
                exc,
            )

        chosen_file = pick_downloaded_sub_file(os.listdir(temp_dir), langs_list)
        if not chosen_file:
            chosen_file = await fetch_timedtext_fallback(http_client, info, langs_list, temp_dir, cookiefile)

        if not chosen_file:
            raise HTTPException(status_code=404, detail="No subtitles found.")

        raw_file_path = os.path.join(temp_dir, chosen_file)
        loop = asyncio.get_running_loop()
        txt_file_path = await loop.run_in_executor(None, clean_subtitles_to_text, raw_file_path)

        background_tasks.add_task(cleanup_temp_dir, temp_dir)
        transferred_to_response = True
        return FileResponse(
            path=txt_file_path,
            filename=os.path.basename(txt_file_path),
            media_type="text/plain",
        )
    finally:
        if not transferred_to_response:
            cleanup_temp_dir(temp_dir)
