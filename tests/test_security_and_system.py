import os
import stat
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.main import app
from app.security import is_valid_api_key
from app.services.gcs import sanitize_blob_name
from app.services.google_auth import build_authorization_url
from app.utils.storage import JsonFileStore
from app.utils.url_safety import UnsafeURLError, probe_remote_headers, validate_remote_url

TEST_API_KEY = next(iter(settings.api_keys))


def test_openapi_schema_builds():
    schema = app.openapi()
    assert schema["info"]["title"] == "UtilityHubAPI"
    paths = set(schema["paths"].keys())
    expected = {
        "/health",
        "/update",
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


def test_sanitize_blob_name():
    assert sanitize_blob_name("report.pdf") == "report.pdf"
    assert sanitize_blob_name("https://storage.googleapis.com/my-bucket/docs%201.pdf") == "docs 1.pdf"

    for bad_name in ("", "../etc/passwd", "a/../../b", "dir\\file.txt"):
        with pytest.raises(HTTPException) as exc:
            sanitize_blob_name(bad_name)
        assert exc.value.status_code == 400


def test_json_file_store_atomic_and_private(tmp_path: Path):
    target = tmp_path / "tokens.json"
    store = JsonFileStore(target, private=True)
    store.save({"client": {"token": "abc"}})
    assert store.load() == {"client": {"token": "abc"}}
    mode = stat.S_IMODE(os.stat(target).st_mode)
    assert mode == 0o600


def test_google_auth_encodes_state_and_errors_when_unconfigured():
    with pytest.raises(HTTPException) as exc:
        build_authorization_url("abc")
    assert exc.value.status_code == 503

    from dataclasses import replace

    configured = replace(settings, google_client_id="cid", google_client_secret="csec")
    with patch("app.services.google_auth.settings", configured):
        url = build_authorization_url("client&extra=1")
    assert "state=client%26extra%3D1" in url
