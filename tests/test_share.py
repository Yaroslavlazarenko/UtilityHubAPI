import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.dependencies import get_http_client
from app.main import app
from app.services import share as share_service
from app.utils.storage import JsonFileStore

TEST_API_KEY = next(iter(settings.api_keys))


@pytest.fixture
def isolated_share(tmp_path: Path, monkeypatch):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "deep-research.md").write_text("# Deep Research\nVerify sources.", encoding="utf-8")

    # Symlink escaping skills_dir should be ignored
    outside_file = tmp_path / "secret.md"
    outside_file.write_text("TOP SECRET", encoding="utf-8")
    (skills_dir / "escape.md").symlink_to(outside_file)

    preset_file = tmp_path / "invite_preset.json"
    preset_file.write_text(
        json.dumps(
            {
                "version": 2,
                "app": "ai-web-client",
                "name": "Live Invite Preset",
                "isLiveInvite": True,
                "syncManagedServices": True,
                "toolsBackendUrl": "https://utils.example.com",
                "toolsApiKey": "shared-default-key",
                "mcpProxyUrl": "https://relay.example.com",
                "mcpApiKey": "shared-default-key",
                "providers": [
                    {
                        "name": "primary",
                        "type": "gemini",
                        "baseUrl": "https://gateway.example.com",
                        "apiKey": "shared-default-key",
                        "models": "",
                        "customHeaders": "",
                        "useServiceKey": True,
                    }
                ],
                "mcpServers": [
                    {
                        "name": "flagged-tool",
                        "url": "https://tool.example.com/sse",
                        "type": "sse",
                        "headers": {"X-API-Key": "other-default"},
                        "enabled": True,
                        "useServiceKey": True,
                    },
                    {
                        "name": "vendor-tool",
                        "url": "https://vendor.example.com/mcp",
                        "type": "http",
                        "headers": {"x-api-key": "vendor-own-key"},
                        "enabled": True,
                    },
                    {
                        "name": "shared-header-tool",
                        "url": "https://legacy-tool.example.com/sse",
                        "type": "sse",
                        "headers": {"X-API-Key": "shared-default-key"},
                        "enabled": True,
                    },
                ],
                "skills": [],
            }
        ),
        encoding="utf-8",
    )

    test_settings = replace(
        settings,
        data_dir=tmp_path,
        invite_preset_file=preset_file,
        managed_skills_dir=skills_dir,
        gateway_base_url="https://gateway.example.com",
        mcp_relay_url="https://relay.example.com",
        utils_base_url="https://utils.example.com",
        canonical_live_token="",
    )
    monkeypatch.setattr(share_service, "settings", test_settings)
    monkeypatch.setattr(share_service, "shares_store", JsonFileStore(tmp_path / "shared_configs.json", private=True))
    return test_settings


def test_build_default_invite_preset_has_no_vendor_servers(isolated_share):
    preset = share_service.build_default_invite_preset()
    assert preset["mcpServers"] == []
    assert len(preset["providers"]) == 1
    assert preset["providers"][0]["useServiceKey"] is True
    assert preset["providers"][0]["apiKey"] == ""


@pytest.mark.asyncio
async def test_static_share_create_and_retrieve(isolated_share):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        create_res = await client.post(
            "/share",
            json={"name": "Sample", "config": {"hello": "world"}},
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert create_res.status_code == 200
        token = create_res.json()["token"]
        assert len(token) >= 10

        get_res = await client.get(f"/share/{token}")
        assert get_res.status_code == 200
        assert get_res.json() == {"hello": "world"}

        assert (await client.get("/share/nonexistent-token")).status_code == 404


@pytest.mark.asyncio
async def test_managed_skills_blocks_symlink_escape(isolated_share):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/share/managed-skills", headers={"X-API-Key": TEST_API_KEY})
    assert res.status_code == 200
    skills = res.json()["skills"]
    assert [s["id"] for s in skills] == ["deep-research"]
    assert "Verify sources." in skills[0]["content"]


@pytest.mark.asyncio
async def test_key_invite_create_reuse_rotate_and_gateway_verify(isolated_share):
    def _mock_gateway_response(request: httpx.Request) -> httpx.Response:
        key = request.headers.get("x-goog-api-key")
        if key == "personal-key-1":
            return httpx.Response(200, json={"models": [{"name": "models/gemini-live-a"}]})
        return httpx.Response(401, json={"error": "unauthorized"})

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Create
        res1 = await client.post(
            "/share/key-invite",
            json={"api_key": "personal-key-1", "label": "Alice"},
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert res1.status_code == 200
        tok1 = res1.json()["token"]
        assert res1.json()["reused"] is False

        # Reuse same token
        res2 = await client.post(
            "/share/key-invite",
            json={"api_key": "personal-key-1", "label": "Alice Updated"},
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert res2.status_code == 200
        assert res2.json()["token"] == tok1
        assert res2.json()["reused"] is True

        # Fetch live config with mocked gateway returning 200
        async def _override_ok():
            async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_gateway_response)) as mocked:
                yield mocked

        app.dependency_overrides[get_http_client] = _override_ok
        try:
            cfg_res = await client.get(f"/share/{tok1}")
        finally:
            app.dependency_overrides.pop(get_http_client, None)
        assert cfg_res.status_code == 200
        cfg = cfg_res.json()
        assert cfg["name"] == "Live Invite (Alice Updated)"
        assert cfg["toolsApiKey"] == "personal-key-1"
        assert cfg["mcpApiKey"] == "personal-key-1"
        assert cfg["providers"][0]["apiKey"] == "personal-key-1"
        assert cfg["providers"][0]["models"] == "gemini-live-a"
        assert "useServiceKey" not in cfg["providers"][0]

        by_name = {srv["name"]: srv for srv in cfg["mcpServers"]}
        assert by_name["flagged-tool"]["headers"]["X-API-Key"] == "personal-key-1"
        assert "useServiceKey" not in by_name["flagged-tool"]
        assert by_name["vendor-tool"]["headers"]["x-api-key"] == "vendor-own-key"
        assert by_name["shared-header-tool"]["headers"]["X-API-Key"] == "personal-key-1"

        # Rotate token
        res3 = await client.post(
            "/share/key-invite",
            json={"api_key": "personal-key-1", "rotate": True},
            headers={"X-API-Key": TEST_API_KEY},
        )
        assert res3.status_code == 200
        tok2 = res3.json()["token"]
        assert tok2 != tok1
        assert (await client.get(f"/share/{tok1}")).status_code == 404

        # Invalid key rejected by gateway -> 404
        res_bad = await client.post(
            "/share/key-invite",
            json={"api_key": "revoked-key"},
            headers={"X-API-Key": TEST_API_KEY},
        )
        bad_tok = res_bad.json()["token"]
        app.dependency_overrides[get_http_client] = _override_ok
        try:
            revoked_res = await client.get(f"/share/{bad_tok}")
        finally:
            app.dependency_overrides.pop(get_http_client, None)
        assert revoked_res.status_code == 404
