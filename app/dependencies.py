"""Shared FastAPI dependencies for managed HTTP clients and services."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
from fastapi import Request


async def get_http_client(request: Request) -> AsyncIterator[httpx.AsyncClient]:
    """Return the app-scoped pooled httpx.AsyncClient, falling back cleanly if lifespan didn't run."""
    client: httpx.AsyncClient | None = getattr(request.app.state, "http_client", None)
    if client is not None:
        yield client
        return
    async with httpx.AsyncClient(timeout=30.0) as fallback_client:
        yield fallback_client
