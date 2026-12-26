"""API key authentication helpers for HTTP and WebSocket routes."""

from __future__ import annotations

import secrets
from typing import Optional

from fastapi import HTTPException, Security, WebSocket
from fastapi.security.api_key import APIKeyHeader, APIKeyQuery

from app.config import settings

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
api_key_query = APIKeyQuery(name="api_key", auto_error=False)


def is_valid_api_key(candidate: Optional[str], valid_keys: frozenset[str] | None = None) -> bool:
    """Constant-time check against configured API keys."""
    if not candidate:
        return False
    allowed = settings.api_keys if valid_keys is None else valid_keys
    if not allowed:
        return False
    matched = False
    for expected in allowed:
        if secrets.compare_digest(candidate, expected):
            matched = True
    return matched


def extract_websocket_api_key(websocket: WebSocket) -> Optional[str]:
    """Read API key from header first, falling back to query parameter."""
    return websocket.headers.get("x-api-key") or websocket.query_params.get("api_key")


async def verify_api_key(
    header_key: Optional[str] = Security(api_key_header),
    query_key: Optional[str] = Security(api_key_query),
) -> str:
    """Validate X-API-Key header (preferred) or api_key query parameter."""
    key = header_key or query_key
    if not is_valid_api_key(key):
        raise HTTPException(status_code=403, detail="Invalid API key")
    assert key is not None
    return key
