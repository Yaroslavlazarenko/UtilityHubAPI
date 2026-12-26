"""Google OAuth2 authorization, token refresh, and atomic token storage."""

from __future__ import annotations

import html
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException

from app.config import settings
from app.utils.storage import JsonFileStore

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"
GOOGLE_OAUTH_SCOPES = "https://www.googleapis.com/auth/drive.file https://www.googleapis.com/auth/userinfo.email"


def get_token_store() -> JsonFileStore:
    """Return a private (0600) JSON store pointing at the configured Google token file."""
    return JsonFileStore(settings.google_tokens_file, private=True)


token_store = get_token_store()


def ensure_google_oauth_configured() -> None:
    """Raise 503 if Google OAuth credentials are missing."""
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(status_code=503, detail="Google OAuth is not configured on the server.")


def build_authorization_url(client_id: str) -> str:
    """Build a properly URL-encoded Google OAuth2 authorization URL."""
    ensure_google_oauth_configured()
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": GOOGLE_OAUTH_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": client_id,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


async def exchange_code_and_store(
    client: httpx.AsyncClient,
    *,
    code: str,
    client_id: str,
) -> tuple[bool, str]:
    """Exchange an OAuth authorization code for tokens and persist them by browser client_id."""
    ensure_google_oauth_configured()
    token_res = await client.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": settings.google_redirect_uri,
        },
        timeout=15.0,
    )
    try:
        token_data: dict[str, Any] = token_res.json()
    except ValueError:
        return False, "Invalid response from Google token endpoint."

    if token_res.status_code >= 400 or "error" in token_data or "access_token" not in token_data:
        err = token_data.get("error_description") or token_data.get("error") or f"HTTP {token_res.status_code}"
        return False, html.escape(str(err))

    user_res = await client.get(
        GOOGLE_USERINFO_URL,
        headers={"Authorization": f"Bearer {token_data['access_token']}"},
        timeout=15.0,
    )
    try:
        user_data: dict[str, Any] = user_res.json()
    except ValueError:
        user_data = {}

    def _mutate(tokens: dict[str, Any]) -> None:
        existing_refresh = (tokens.get(client_id) or {}).get("refresh_token")
        tokens[client_id] = {
            "access_token": token_data["access_token"],
            "refresh_token": token_data.get("refresh_token", existing_refresh),
            "email": user_data.get("email"),
        }

    token_store.update(_mutate)
    return True, ""


def _is_revoked_token_error(status_code: int, data: dict[str, Any]) -> bool:
    """Return True only when Google explicitly rejects the refresh token as revoked/invalid."""
    if status_code >= 500 or status_code == 429:
        return False
    error_code = str(data.get("error") or "").strip().lower()
    if error_code == "invalid_grant":
        return True
    if status_code == 401 and error_code not in ("temporarily_unavailable", "server_error", "rate_limit_exceeded"):
        return True
    return False


async def refresh_access_token(client: httpx.AsyncClient, client_id: str) -> dict[str, Any]:
    """Refresh and return an access token for client_id, deleting only explicitly revoked entries."""
    ensure_google_oauth_configured()
    tokens = token_store.load()
    user_data = tokens.get(client_id)

    if not user_data or not user_data.get("refresh_token"):
        raise HTTPException(status_code=401, detail="Not connected to Google or missing refresh token")

    res = await client.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "refresh_token": user_data["refresh_token"],
            "grant_type": "refresh_token",
        },
        timeout=15.0,
    )
    try:
        data: dict[str, Any] = res.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="Invalid response from Google OAuth server") from exc

    if res.status_code >= 400 or "error" in data or "access_token" not in data:
        if _is_revoked_token_error(res.status_code, data):
            token_store.update(lambda current: current.pop(client_id, None))
            raise HTTPException(status_code=401, detail="Refresh token expired or revoked")
        if res.status_code in (429, 503):
            raise HTTPException(status_code=503, detail="Google OAuth service temporarily unavailable")
        raise HTTPException(status_code=502, detail="Failed to refresh Google OAuth token")

    def _mutate(current: dict[str, Any]) -> dict[str, Any]:
        entry = current.get(client_id)
        if not isinstance(entry, dict):
            entry = {}
            current[client_id] = entry
        entry["access_token"] = data["access_token"]
        if data.get("refresh_token"):
            entry["refresh_token"] = data["refresh_token"]
        return {"access_token": data["access_token"], "email": entry.get("email")}

    return token_store.update(_mutate)


def disconnect_client(client_id: str) -> None:
    """Remove stored OAuth tokens for the given browser client_id."""
    token_store.update(lambda tokens: tokens.pop(client_id, None))
