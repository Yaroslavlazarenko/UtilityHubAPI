"""Configuration sharing, live invite assembly, and managed skill loading."""

from __future__ import annotations

import copy
import logging
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import HTTPException

from app.config import settings
from app.utils.storage import JsonFileStore

logger = logging.getLogger(__name__)


def get_shares_store() -> JsonFileStore:
    """Return a thread-safe atomic JSON store for shared configs."""
    return JsonFileStore(settings.shares_file, private=True)


shares_store = get_shares_store()


def build_default_invite_preset() -> dict[str, Any]:
    """Construct an invite preset strictly from environment variables (no hardcoded private defaults)."""
    providers: list[dict[str, Any]] = []
    if settings.gateway_base_url:
        providers.append(
            {
                "name": settings.invite_provider_name,
                "type": "gemini",
                "baseUrl": settings.gateway_base_url,
                "apiKey": settings.default_service_key,
                "models": settings.invite_default_models,
                "customHeaders": "",
            }
        )

    mcp_servers: list[dict[str, Any]] = []
    if settings.exa_mcp_url:
        headers = {"x-api-key": settings.exa_api_key} if settings.exa_api_key else {}
        mcp_servers.append(
            {
                "name": "exa",
                "url": settings.exa_mcp_url,
                "type": "http",
                "headers": headers,
                "enabled": True,
            }
        )
    if settings.e2b_mcp_url:
        headers = {"x-e2b-api-key": settings.e2b_api_key} if settings.e2b_api_key else {}
        mcp_servers.append(
            {
                "name": "e2b",
                "url": settings.e2b_mcp_url,
                "type": "sse",
                "headers": headers,
                "enabled": True,
            }
        )
    if settings.search_mcp_url:
        headers = {"X-API-Key": settings.default_service_key} if settings.default_service_key else {}
        mcp_servers.append(
            {
                "name": "search",
                "url": settings.search_mcp_url,
                "type": "sse",
                "headers": headers,
                "enabled": True,
            }
        )

    preset: dict[str, Any] = {
        "version": 2,
        "app": "ai-web-client",
        "name": "Live Invite Preset",
        "isLiveInvite": True,
        "syncManagedServices": True,
        "useGcsBucket": False,
        "rawDocumentMode": False,
        "toolsBackendUrl": settings.utils_base_url,
        "toolsApiKey": settings.default_service_key,
        "mcpProxyUrl": settings.mcp_relay_url,
        "mcpApiKey": settings.default_service_key,
        "providers": providers,
        "mcpServers": mcp_servers,
        "skills": [
            {
                "id": "builtin-artifacts",
                "name": "Rich HTML & Artifacts",
                "enabled": True,
                "builtin": True,
            },
        ],
    }
    if settings.invite_selected_model_id:
        preset["selectedModelId"] = settings.invite_selected_model_id
    if settings.invite_title_model_id:
        preset["titleModelId"] = settings.invite_title_model_id
    if settings.invite_alt_model_id:
        preset["altModelId"] = settings.invite_alt_model_id
    return preset


def load_invite_preset() -> dict[str, Any]:
    """Load invite preset from INVITE_PRESET_FILE (or data/invite_preset.json), else build from env."""
    preset_path = settings.resolved_invite_preset_file
    if preset_path.is_file():
        store = JsonFileStore(preset_path)
        loaded = store.load()
        if loaded:
            return copy.deepcopy(loaded)
    return build_default_invite_preset()


async def fetch_live_gemini_models_with_status(
    http_client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
) -> tuple[Optional[str], Optional[int]]:
    """Fetch comma-separated Gemini model names and HTTP status from a provider gateway."""
    clean_url = (base_url or "").strip().rstrip("/")
    if not clean_url:
        return None, None
    try:
        resp = await http_client.get(
            f"{clean_url}/v1beta/models",
            headers={"x-goog-api-key": api_key} if api_key else {},
            timeout=5.0,
        )
        if resp.status_code != 200:
            return None, resp.status_code
        data = resp.json()
        raw_models = data.get("models") or []
        names = [
            str(item.get("name", "")).replace("models/", "", 1).strip()
            for item in raw_models
            if isinstance(item, dict) and item.get("name")
        ]
        names = [name for name in names if name]
        return (",".join(names) if names else None), 200
    except Exception as exc:
        logger.debug("Failed to fetch live models from %s: %s", clean_url, exc)
        return None, None


def apply_service_key(preset: dict[str, Any], service_key: str) -> dict[str, Any]:
    """Substitute a personal API key into the managed-service slots of a live invite preset."""
    key = (service_key or "").strip()
    if not key:
        return preset

    preset["toolsApiKey"] = key
    preset["mcpApiKey"] = key

    gateway_base = settings.gateway_base_url.rstrip("/").lower()
    provider_name = settings.invite_provider_name.strip().lower()
    for prov in preset.get("providers") or []:
        if not isinstance(prov, dict):
            continue
        base_url = str(prov.get("baseUrl") or "").strip().rstrip("/").lower()
        prov_name = str(prov.get("name") or "").strip().lower()
        if (gateway_base and base_url == gateway_base) or (provider_name and prov_name == provider_name):
            prov["apiKey"] = key

    search_url = settings.search_mcp_url.rstrip("/").lower()
    for srv in preset.get("mcpServers") or []:
        if not isinstance(srv, dict):
            continue
        srv_url = str(srv.get("url") or "").strip().rstrip("/").lower()
        srv_name = str(srv.get("name") or "").strip().lower()
        is_search_srv = (
            srv_name == "search"
            or (search_url and srv_url == search_url)
            or "search-mcp" in srv_url
        )
        if is_search_srv:
            headers = srv.get("headers")
            if not isinstance(headers, dict):
                headers = {}
                srv["headers"] = headers
            for hk in list(headers.keys()):
                if hk.lower() == "x-api-key":
                    del headers[hk]
            headers["X-API-Key"] = key

    return preset


def _humanize_skill_name(skill_id: str) -> str:
    return " ".join(part.capitalize() for part in skill_id.replace("_", "-").split("-") if part)


def load_managed_skills(skills_dir: Path | None = None) -> list[dict[str, Any]]:
    """Load markdown skill definitions from data/skills (safely skipping symlinks escaping the dir)."""
    root = (skills_dir or settings.resolved_managed_skills_dir).resolve()
    if not root.is_dir():
        return []

    skills: list[dict[str, Any]] = []
    for skill_path in sorted(root.glob("*.md")):
        try:
            resolved = skill_path.resolve()
            resolved.relative_to(root)
            if not resolved.is_file():
                continue
            content = resolved.read_text(encoding="utf-8").strip()
            if not content:
                continue
            skill_id = resolved.stem
            skills.append(
                {
                    "id": skill_id,
                    "name": _humanize_skill_name(skill_id),
                    "content": content,
                    "enabled": True,
                    "builtin": False,
                }
            )
        except Exception as exc:
            logger.warning("Failed to load managed skill %s: %s", skill_path.name, exc)
    return skills


def merge_managed_skills(
    preset_skills: list[Any],
    managed_skills: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge backend-managed skill contents into a preset's skill list."""
    merged: list[dict[str, Any]] = [copy.deepcopy(s) for s in preset_skills if isinstance(s, dict)]
    for managed in managed_skills:
        skill_id = managed["id"]
        skill_name = managed["name"].strip().lower()
        match = next(
            (
                item
                for item in merged
                if item.get("id") in (skill_id, f"builtin-{skill_id}")
                or str(item.get("name", "")).strip().lower() == skill_name
            ),
            None,
        )
        if match is not None:
            match["id"] = skill_id
            match["name"] = managed["name"]
            match["content"] = managed["content"]
            match["builtin"] = False
            match.setdefault("enabled", True)
        else:
            merged.append(copy.deepcopy(managed))
    return merged


async def build_live_invite_config(
    http_client: httpx.AsyncClient,
    *,
    service_key: Optional[str] = None,
    label: Optional[str] = None,
    verify_key: bool = False,
) -> dict[str, Any]:
    """Build an up-to-date invite configuration with live provider models and managed skills."""
    preset = load_invite_preset()
    if service_key:
        apply_service_key(preset, service_key)
    if label:
        preset["name"] = f"Live Invite ({label})"
    preset["isLiveInvite"] = True
    preset["syncManagedServices"] = True
    preset["updatedAt"] = datetime.now(timezone.utc).isoformat()

    gateway_base = settings.gateway_base_url.rstrip("/").lower()
    verified_gateway = False
    for prov in preset.get("providers") or []:
        if isinstance(prov, dict) and prov.get("type") == "gemini" and prov.get("baseUrl"):
            base_url = str(prov.get("baseUrl", "")).strip()
            live_models, status_code = await fetch_live_gemini_models_with_status(
                http_client,
                base_url,
                str(prov.get("apiKey", "")),
            )
            if verify_key and gateway_base and base_url.rstrip("/").lower() == gateway_base:
                verified_gateway = True
                if status_code in (401, 403):
                    raise HTTPException(status_code=404, detail="Configuration link not found or expired")
                if status_code != 200:
                    raise HTTPException(status_code=503, detail="Gateway unavailable to verify invite key")
            if live_models:
                prov["models"] = live_models

    if verify_key and not verified_gateway:
        if not gateway_base:
            raise HTTPException(status_code=503, detail="GATEWAY_BASE_URL is not configured to verify invite key")
        _, status_code = await fetch_live_gemini_models_with_status(
            http_client,
            settings.gateway_base_url,
            service_key or "",
        )
        if status_code in (401, 403):
            raise HTTPException(status_code=404, detail="Configuration link not found or expired")
        if status_code != 200:
            raise HTTPException(status_code=503, detail="Gateway unavailable to verify invite key")

    managed_skills = load_managed_skills()
    preset["skills"] = merge_managed_skills(preset.get("skills") or [], managed_skills)
    return preset


def generate_share_token(existing: dict[str, Any]) -> str:
    """Generate a unique URL-safe share token that does not collide with existing or legacy tokens."""
    reserved = set(existing.keys()) | set(settings.legacy_live_tokens)
    for _ in range(32):
        tok = secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:12]
        if len(tok) >= 10 and tok not in reserved:
            return tok
    return secrets.token_hex(6)


def resolve_canonical_live_token(shares: dict[str, Any]) -> str:
    """Choose the canonical live invite token, honoring CANONICAL_LIVE_TOKEN when set."""
    if settings.canonical_live_token:
        return settings.canonical_live_token
    for tok, entry in shares.items():
        if isinstance(entry, dict) and entry.get("live") and not entry.get("service_key"):
            return tok
    return generate_share_token(shares)


def create_share_entry(name: Optional[str], config: dict[str, Any], live: bool) -> dict[str, Any]:
    """Create and persist a shared configuration snapshot."""
    shares = shares_store.load()
    token = generate_share_token(shares)
    is_live = bool(live or (config or {}).get("isLiveInvite"))
    shares[token] = {
        "name": name or "Preset",
        "config": config,
        "live": is_live,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    shares_store.save(shares)
    return {"token": token, "live": is_live, "success": True}


async def get_or_create_live_token(http_client: httpx.AsyncClient) -> dict[str, Any]:
    """Return the canonical live invite token, creating or marking it if absent."""
    shares = shares_store.load()

    canonical = settings.canonical_live_token
    if canonical and canonical in shares and isinstance(shares[canonical], dict):
        if not shares[canonical].get("live"):
            shares[canonical]["live"] = True
            shares_store.save(shares)
        return {"token": canonical, "success": True}

    if not canonical:
        for tok, entry in shares.items():
            if isinstance(entry, dict) and entry.get("live") and not entry.get("service_key"):
                return {"token": tok, "success": True}

    token = resolve_canonical_live_token(shares)
    shares[token] = {
        "name": "Master Preset",
        "config": await build_live_invite_config(http_client),
        "live": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    shares_store.save(shares)
    return {"token": token, "success": True}


def create_or_get_key_invite(
    *,
    api_key: str,
    label: Optional[str],
    rotate: bool,
) -> dict[str, Any]:
    """Create, reuse, or rotate a live invite token bound to a personal service API key."""
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise HTTPException(status_code=400, detail="api_key must not be empty")
    clean_label = (label or "").strip() or None

    shares = shares_store.load()
    matching_tokens = [
        tok
        for tok, entry in shares.items()
        if isinstance(entry, dict) and entry.get("live") and entry.get("service_key") == clean_key
    ]

    if matching_tokens and not rotate:
        tok = matching_tokens[0]
        entry = shares[tok]
        if clean_label and entry.get("label") != clean_label:
            entry["label"] = clean_label
            entry["name"] = f"Invite: {clean_label}"
            shares_store.save(shares)
        return {"token": tok, "live": True, "reused": True, "success": True}

    if matching_tokens and rotate:
        for old_tok in matching_tokens:
            shares.pop(old_tok, None)

    token = generate_share_token(shares)
    shares[token] = {
        "name": f"Invite: {clean_label}" if clean_label else "Personal Live Invite",
        "label": clean_label,
        "service_key": clean_key,
        "config": {},
        "live": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    shares_store.save(shares)
    return {"token": token, "live": True, "reused": False, "success": True}


async def retrieve_shared_config(http_client: httpx.AsyncClient, token: str) -> dict[str, Any]:
    """Retrieve a static snapshot or dynamically assembled live invite config by token."""
    shares = shares_store.load()
    clean_token = token.strip()
    if clean_token not in shares:
        raise HTTPException(status_code=404, detail="Configuration link not found or expired")

    entry = shares[clean_token]
    is_live = bool(
        entry.get("live")
        or clean_token in settings.legacy_live_tokens
        or (entry.get("config") or {}).get("isLiveInvite")
    )
    if is_live:
        service_key = (entry.get("service_key") or "").strip() or None
        if service_key:
            return await build_live_invite_config(
                http_client,
                service_key=service_key,
                label=entry.get("label"),
                verify_key=True,
            )
        return await build_live_invite_config(http_client)

    return entry["config"]
