"""System management endpoints: healthcheck and MIME type detection."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException

from app.config import settings
from app.dependencies import get_http_client
from app.security import verify_api_key
from app.utils.url_safety import DEFAULT_BROWSER_USER_AGENT, UnsafeURLError, probe_remote_headers

router = APIRouter(tags=["System"])

DEFAULT_PROBE_HEADERS = {"User-Agent": DEFAULT_BROWSER_USER_AGENT}


@router.get("/health")
async def healthcheck():
    """Lightweight liveness probe."""
    return {"status": "ok"}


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
