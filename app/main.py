"""FastAPI application entry point."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import audio, gcs, google_auth, share, subtitles, system, tts
from app.services.gcs import gcs_service
from app.services.updater import auto_updater

logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s - %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage shared HTTP client pool and optional background tasks."""
    if not settings.api_keys:
        logger.warning(
            "No API_KEY/API_KEYS configured; all authenticated endpoints will reject requests with 403."
        )

    app.state.http_client = httpx.AsyncClient(timeout=30.0)
    background_tasks: list[asyncio.Task] = [
        asyncio.create_task(asyncio.to_thread(gcs_service.clear_bucket)),
    ]
    if settings.enable_auto_update:
        background_tasks.append(asyncio.create_task(auto_updater()))

    try:
        yield
    finally:
        for task in background_tasks:
            task.cancel()
        await asyncio.gather(*background_tasks, return_exceptions=True)
        await app.state.http_client.aclose()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    application = FastAPI(
        title="UtilityHubAPI",
        description=(
            "Self-hosted FastAPI utility hub providing YouTube subtitle extraction, "
            "real-time speech-to-text, Edge TTS synthesis, GCS signed uploads, "
            "Google OAuth token management, and shareable client configuration presets."
        ),
        lifespan=lifespan,
    )

    allow_all_origins = list(settings.cors_origins) == ["*"]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=not allow_all_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition", "X-Selected-Voice"],
    )

    application.include_router(subtitles.router)
    application.include_router(system.router)
    application.include_router(audio.router)
    application.include_router(tts.router)
    application.include_router(google_auth.router)
    application.include_router(gcs.router)
    application.include_router(share.router)
    return application


app = create_app()
