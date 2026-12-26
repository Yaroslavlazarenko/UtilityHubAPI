"""Configuration sharing, live invites, and managed skill endpoints."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends

from app.dependencies import get_http_client
from app.schemas.share import CreateShareRequest, KeyInviteRequest
from app.security import verify_api_key
from app.services.share import (
    create_or_get_key_invite as create_or_get_key_invite_service,
    create_share_entry,
    get_or_create_live_token as get_or_create_live_token_service,
    load_managed_skills,
    retrieve_shared_config,
)

router = APIRouter(prefix="/share", tags=["Configuration Sharing"])


@router.post("")
async def create_shared_config(req: CreateShareRequest, api_key: str = Depends(verify_api_key)):
    """Create a persistent unguessable token for a shared configuration."""
    return create_share_entry(req.name, req.config, req.live)


@router.get("/live-token")
async def get_or_create_live_token(
    api_key: str = Depends(verify_api_key),
    http_client: httpx.AsyncClient = Depends(get_http_client),
):
    """Return the canonical live invite token (creating or marking it if missing)."""
    return await get_or_create_live_token_service(http_client)


@router.post("/key-invite")
async def create_or_get_key_invite(req: KeyInviteRequest, api_key: str = Depends(verify_api_key)):
    """Create or reuse a live invite token bound to a specific personal API key."""
    return create_or_get_key_invite_service(api_key=req.api_key, label=req.label, rotate=req.rotate)


@router.get("/managed-skills")
async def get_managed_skills(api_key: str = Depends(verify_api_key)):
    """Return backend-managed skills (with markdown content) for authenticated clients."""
    return {"skills": load_managed_skills()}


@router.get("/{token}")
async def get_shared_config(
    token: str,
    http_client: httpx.AsyncClient = Depends(get_http_client),
):
    """Retrieve a shared configuration by token. Live invites always resolve fresh services."""
    return await retrieve_shared_config(http_client, token)
