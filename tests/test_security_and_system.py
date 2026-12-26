import os
import stat
import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.config import Settings, settings
from app.main import app
from app.security import is_valid_api_key
from app.services import google_auth
from app.services.gcs import GCSService, sanitize_blob_name
from app.services.google_auth import build_authorization_url, refresh_access_token
from app.utils.storage import JsonFileStore
from app.utils.url_safety import (
    UnsafeURLError,
    fetch_url_with_safe_redirects,
    probe_remote_headers,
    validate_remote_url,
)

TEST_API_KEY = next(iter(settings.api_keys))


def test_openapi_schema_builds():
    schema = app.openapi()
    assert schema["info"]["title"] == "UtilityHubAPI"
    paths = set(schema["paths"].keys())
    assert "/update" not in paths
    expected = {
        "/health",
        "/get-mime-type",
        "/list-subtitles",
        "/get-subtitles",
        "/transcribe",
        "/tts",
        "/tts/voices",
        "/tts/languages",
        "/gcs/generate-upload-url",
        "/gcs/check-files",
        "/gcs/register-file",
        "/auth/google/login",
        "/auth/google/callback",
        "/auth/google/token",
        "/auth/google/disconnect",
        "/share",
        "/share/live-token",
        "/share/key-invite",
        "/share/managed-skills",
        "/share/{token}",
    }
    assert expected.issubset(paths)


@pytest.mark.asyncio
async def test_health_endpoint_is_public():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_update_endpoint_removed():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/update", headers={"X-API-Key": TEST_API_KEY})
    assert res.status_code == 404


def test_empty_api_keys_always_reject():
    assert is_valid_api_key("anything", frozenset()) is False
    assert is_valid_api_key("", frozenset({"secret"})) is False
    assert is_valid_api_key("secret", frozenset({"secret"})) is True


def test_url_safety_blocks_private_and_non_http_schemes():
    for bad_url in (
        "file:///etc/passwd",
        "ftp://example.com/file",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/secret",
        "http://[::1]/secret",
        "https://user:pass@93.184.216.34/",
    ):
        with pytest.raises(UnsafeURLError):
            validate_remote_url(bad_url)

    assert validate_remote_url("https://93.184.216.34/file.pdf") == "https://93.184.216.34/file.pdf"


@pytest.mark.asyncio
async def test_probe_remote_headers_blocks_redirect_to_private_ip():
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:8000/secret"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        with pytest.raises(UnsafeURLError):
            await probe_remote_headers(client, "https://93.184.216.34/start", headers={})


@pytest.mark.asyncio
async def test_probe_remote_headers_returns_final_redirected_url():
    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://93.184.216.34/start":
            return httpx.Response(302, headers={"Location": "https://93.184.216.34/final.pdf"})
        return httpx.Response(200, headers={"Content-Type": "application/pdf; charset=binary"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        final_url, mime_type = await probe_remote_headers(
            client,
            "https://93.184.216.34/start",
            headers={},
        )
    assert final_url == "https://93.184.216.34/final.pdf"
    assert mime_type == "application/pdf"


@pytest.mark.asyncio
async def test_fetch_url_with_safe_redirects_blocks_private_hop():
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:8895/health"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        with pytest.raises(UnsafeURLError):
            await fetch_url_with_safe_redirects(client, "https://93.184.216.34/caption")


def test_sanitize_blob_name():
    assert sanitize_blob_name("report.pdf") == "report.pdf"
    assert sanitize_blob_name("https://storage.googleapis.com/my-bucket/docs%201.pdf") == "docs 1.pdf"

    for bad_name in ("", "../etc/passwd", "a/../../b", "dir\\file.txt"):
        with pytest.raises(HTTPException) as exc:
            sanitize_blob_name(bad_name)
        assert exc.value.status_code == 400


def test_gcs_defaults_and_dead_state_removed():
    assert Settings().gcs_clear_on_startup is False
    service = GCSService(bucket_name="")
    assert not hasattr(service, "_known_files")


def test_json_file_store_atomic_and_private(tmp_path: Path):
    target = tmp_path / "tokens.json"
    store = JsonFileStore(target, private=True)
    store.save({"client": {"token": "abc"}})
    assert store.load() == {"client": {"token": "abc"}}
    mode = stat.S_IMODE(os.stat(target).st_mode)
    assert mode == 0o600


def test_json_file_store_update_is_thread_safe(tmp_path: Path):
    target = tmp_path / "concurrent.json"
    store = JsonFileStore(target, private=True)
    threads = []

    def _worker(idx: int) -> None:
        for j in range(10):
            key = f"t{idx}-k{j}"
            store.update(lambda data, k=key: data.__setitem__(k, idx))

    for i in range(8):
        thread = threading.Thread(target=_worker, args=(i,))
        threads.append(thread)
        thread.start()
    for thread in threads:
        thread.join()

    data = store.load()
    assert len(data) == 80


def test_google_auth_encodes_state_and_errors_when_unconfigured():
    with pytest.raises(HTTPException) as exc:
        build_authorization_url("abc")
    assert exc.value.status_code == 503

    configured = replace(settings, google_client_id="cid", google_client_secret="csec")
    with patch("app.services.google_auth.settings", configured):
        url = build_authorization_url("client&extra=1")
    assert "state=client%26extra%3D1" in url


@pytest.mark.asyncio
async def test_google_refresh_preserves_token_on_transient_errors_and_deletes_on_revoked(tmp_path: Path):
    store = JsonFileStore(tmp_path / "google_tokens.json", private=True)
    store.save({"c1": {"access_token": "old", "refresh_token": "rt-1", "email": "u@example.com"}})
    configured = replace(settings, google_client_id="cid", google_client_secret="csec")

    with (
        patch.object(google_auth, "settings", configured),
        patch.object(google_auth, "token_store", store),
    ):
        # Transient 500 -> 502, refresh token retained
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(500, json={"error": "server_error"}))
        ) as client:
            with pytest.raises(HTTPException) as exc_500:
                await refresh_access_token(client, "c1")
        assert exc_500.value.status_code == 502
        assert store.load()["c1"]["refresh_token"] == "rt-1"

        # Transient 503 -> 503, refresh token retained
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(503, json={"error": "temporarily_unavailable"}))
        ) as client:
            with pytest.raises(HTTPException) as exc_503:
                await refresh_access_token(client, "c1")
        assert exc_503.value.status_code == 503
        assert store.load()["c1"]["refresh_token"] == "rt-1"

        # Explicit revocation -> 401, token deleted
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(400, json={"error": "invalid_grant"}))
        ) as client:
            with pytest.raises(HTTPException) as exc_revoked:
                await refresh_access_token(client, "c1")
        assert exc_revoked.value.status_code == 401
        assert "c1" not in store.load()
