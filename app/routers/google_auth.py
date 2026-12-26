"""Google OAuth2 endpoints for per-browser token management."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

from app.dependencies import get_http_client
from app.security import verify_api_key
from app.services.google_auth import (
    build_authorization_url,
    disconnect_client,
    exchange_code_and_store,
    refresh_access_token,
)

router = APIRouter(tags=["Google Auth"])


@router.get("/auth/google/login")
async def google_login(client_id: str):
    """Redirect to Google OAuth consent screen. The client_id is passed via state."""
    if not client_id.strip():
        raise HTTPException(status_code=400, detail="Missing client_id")
    return RedirectResponse(build_authorization_url(client_id.strip()))


@router.get("/auth/google/callback")
async def google_callback(
    code: str,
    state: str,
    http_client: httpx.AsyncClient = Depends(get_http_client),
):
    """Handle Google OAuth callback and persist tokens keyed by browser client_id."""
    ok, error_html = await exchange_code_and_store(http_client, code=code, client_id=state)
    if not ok:
        return HTMLResponse(f"<h1>OAuth Error</h1><p>{error_html}</p>", status_code=400)
    return HTMLResponse("<script>window.close();</script>")


@router.get("/auth/google/token")
async def get_google_token(
    api_key: str = Depends(verify_api_key),
    x_client_id: str | None = Header(None),
    http_client: httpx.AsyncClient = Depends(get_http_client),
):
    """Return a fresh access token for the given browser client_id."""
    if not x_client_id:
        raise HTTPException(status_code=400, detail="Missing X-Client-ID header")
    return await refresh_access_token(http_client, x_client_id)


@router.post("/auth/google/disconnect")
async def disconnect_google(
    api_key: str = Depends(verify_api_key),
    x_client_id: str | None = Header(None),
):
    """Remove stored OAuth tokens for the given browser client_id."""
    if x_client_id:
        disconnect_client(x_client_id)
    return {"status": "ok"}
