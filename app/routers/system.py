"""System management endpoints: healthcheck, yt-dlp updates, and MIME type detection."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException

from app.config import settings
from app.dependencies import get_http_client
from app.security import verify_api_key
from app.services.updater import restart_server, run_yt_dlp_update
from app.utils.url_safety import UnsafeURLError, probe_remote_headers

router = APIRouter(tags=["System"])

DEFAULT_PROBE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}


@router.get("/health")
async def healthcheck():
    """Lightweight liveness probe."""
    return {"status": "ok"}


@router.post("/update")
async def update_yt_dlp(background_tasks: BackgroundTasks, api_key: str = Depends(verify_api_key)):
    """Update yt-dlp to the latest version and restart the server if upgraded."""
    try:
        updated, logs = await run_yt_dlp_update()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if updated:
        background_tasks.add_task(restart_server)
        message = "Updated successfully. Server will restart in 2 seconds."
    else:
        message = "Already up to date."

    return {
        "status": "success",
        "message": message,
        "logs": logs,
    }


@router.get("/get-mime-type")
async def get_mime_type(
    url: str,
    api_key: str = Depends(verify_api_key),
    http_client: httpx.AsyncClient = Depends(get_http_client),
):
    """Detect the MIME type of a remote file by reading its HTTP headers."""
    try:
        target_url, mime_type = await probe_remote_headers(
            http_client,
            url,
            headers=DEFAULT_PROBE_HEADERS,
            allow_private=settings.allow_private_network_urls,
        )
        return {"url": target_url, "mime_type": mime_type}
    except UnsafeURLError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to fetch file headers: {exc}") from exc
