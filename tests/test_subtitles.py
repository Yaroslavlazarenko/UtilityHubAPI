import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.dependencies import get_http_client
from app.main import app
from app.services.subtitles import fetch_timedtext_fallback, pick_downloaded_sub_file, resolve_orig_langs
from app.utils.text import clean_subtitles_to_text

TEST_API_KEY = next(iter(settings.api_keys))


def test_clean_subtitles_handles_json3_xml_entities_and_rolling_vtt(tmp_path: Path):
    # 1. json3 with leading whitespace and HTML entities
    json3_path = tmp_path / "sample.json3"
    json3_path.write_text(
        "  \n"
        + json.dumps(
            {
                "events": [
                    {"segs": [{"utf8": "It&#39;s "}, {"utf8": "fine &amp; ready."}]},
                    {"segs": [{"utf8": "\n"}]},
                    {"segs": [{"utf8": "Next line."}]},
                ]
            }
        ),
        encoding="utf-8",
    )
    txt_path = clean_subtitles_to_text(str(json3_path))
    assert Path(txt_path).read_text(encoding="utf-8") == "It's fine & ready. Next line."

    # 2. srv1/ttml XML with HTML entities
    xml_path = tmp_path / "sample.srv1"
    xml_path.write_text(
        '  <?xml version="1.0" encoding="utf-8"?><transcript><text start="0" dur="1">I&#39;m &quot;here&quot;</text></transcript>',
        encoding="utf-8",
    )
    txt_xml = clean_subtitles_to_text(str(xml_path))
    assert Path(txt_xml).read_text(encoding="utf-8") == 'I\'m "here"'

    # 3. Rolling VTT captions deduplicate overlapping lines
    vtt_path = tmp_path / "sample.vtt"
    vtt_path.write_text(
        "WEBVTT\nKind: captions\nLanguage: en\n\n"
        "00:00:00.000 --> 00:00:02.000\n<c>Hello world</c>\n\n"
        "00:00:02.000 --> 00:00:04.000\nHello world\nSecond line\n\n"
        "00:00:04.000 --> 00:00:06.000\nSecond line\nThird line\n",
        encoding="utf-8",
    )
    txt_vtt = clean_subtitles_to_text(str(vtt_path))
    assert Path(txt_vtt).read_text(encoding="utf-8") == "Hello world Second line Third line"


def test_resolve_orig_langs_handles_non_orig_auto_and_manual_language_preference():
    assert resolve_orig_langs(
        {
            "language": "de",
            "automatic_captions": {"en-orig": [], "de-orig": [], "de": []},
            "subtitles": {},
        }
    ) == ["de-orig", "de"]

    assert resolve_orig_langs(
        {
            "language": "ru",
            "automatic_captions": {"en": [], "ru": []},
            "subtitles": {},
        }
    ) == ["ru"]

    assert resolve_orig_langs(
        {
            "language": "es",
            "automatic_captions": {},
            "subtitles": {"ar": [], "es": [], "en": []},
        }
    ) == ["es"]


def test_pick_downloaded_sub_file_prefers_requested_language_order():
    files = ["vid.en.vtt", "vid.en-orig.vtt"]
    assert pick_downloaded_sub_file(files, ["en-orig", "en"]) == "vid.en-orig.vtt"


@pytest.mark.asyncio
async def test_list_subtitles_reports_bot_check_when_empty():
    with (
        patch("app.routers.subtitles.validate_remote_url", side_effect=lambda url, **_: url),
        patch(
            "app.services.subtitles.extract_info_sync",
            return_value=({"subtitles": {}, "automatic_captions": {}}, "tv,web", True),
        ),
    ):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get(
                "/list-subtitles",
                params={"url": "https://youtu.be/test123"},
                headers={"X-API-Key": TEST_API_KEY},
            )
    assert res.status_code == 502
    assert "bot verification" in res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_get_subtitles_uses_direct_timedtext_fallback_when_ytdlp_download_fails():
    fake_info = {
        "is_live": False,
        "language": "en",
        "subtitles": {},
        "automatic_captions": {
            "en-orig": [{"ext": "vtt", "url": "https://example.com/subs.vtt"}],
        },
    }

    async def _override_http():
        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nHello fallback\n")

        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as mocked:
            yield mocked

    app.dependency_overrides[get_http_client] = _override_http
    try:
        with (
            patch("app.routers.subtitles.validate_remote_url", side_effect=lambda url, **_: url),
            patch("app.utils.url_safety.validate_remote_url", side_effect=lambda url, **_: url),
            patch("app.services.subtitles.extract_info_sync", return_value=(fake_info, "tv,web", False)),
            patch("app.services.subtitles.download_subs_sync", side_effect=RuntimeError("429 Too Many Requests")),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                res = await client.get(
                    "/get-subtitles",
                    params={"url": "https://youtu.be/test123", "lang": "orig"},
                    headers={"X-API-Key": TEST_API_KEY},
                )
    finally:
        app.dependency_overrides.pop(get_http_client, None)
    assert res.status_code == 200
    assert res.text == "Hello fallback"


@pytest.mark.asyncio
async def test_list_subtitles_rejects_private_ip():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get(
            "/list-subtitles",
            params={"url": "http://127.0.0.1:8080/internal"},
            headers={"X-API-Key": TEST_API_KEY},
        )
    assert res.status_code == 400


@pytest.mark.asyncio
async def test_get_subtitles_cleans_up_temp_dir_on_errors(tmp_path: Path):
    created_dirs: list[Path] = []
    real_mkdtemp = __import__("tempfile").mkdtemp

    def _track_mkdtemp(*args, **kwargs):
        path = real_mkdtemp(dir=str(tmp_path))
        created_dirs.append(Path(path))
        return path

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with (
            patch("app.routers.subtitles.validate_remote_url", side_effect=lambda url, **_: url),
            patch("app.routers.subtitles.tempfile.mkdtemp", side_effect=_track_mkdtemp),
        ):
            # 400: extract_info fails
            with patch("app.services.subtitles.extract_info_sync", side_effect=RuntimeError("boom")):
                r400 = await client.get(
                    "/get-subtitles",
                    params={"url": "https://youtu.be/test123"},
                    headers={"X-API-Key": TEST_API_KEY},
                )
            assert r400.status_code == 400

            # 502: bot verification blocked
            with patch(
                "app.services.subtitles.extract_info_sync",
                return_value=({"subtitles": {}, "automatic_captions": {}}, "tv,web", True),
            ):
                r502 = await client.get(
                    "/get-subtitles",
                    params={"url": "https://youtu.be/test123"},
                    headers={"X-API-Key": TEST_API_KEY},
                )
            assert r502.status_code == 502

            # 404: no subtitles found
            with patch(
                "app.services.subtitles.extract_info_sync",
                return_value=({"subtitles": {}, "automatic_captions": {}}, "tv,web", False),
            ):
                r404 = await client.get(
                    "/get-subtitles",
                    params={"url": "https://youtu.be/test123"},
                    headers={"X-API-Key": TEST_API_KEY},
                )
            assert r404.status_code == 404

    assert len(created_dirs) == 3
    for d in created_dirs:
        assert not d.exists(), f"Temp dir leaked: {d}"


@pytest.mark.asyncio
async def test_fetch_timedtext_fallback_blocks_redirect_to_private_ip(tmp_path: Path):
    info = {
        "automatic_captions": {
            "en": [{"ext": "vtt", "url": "https://93.184.216.34/subs.vtt"}],
        },
        "subtitles": {},
    }
    requested_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:8895/health"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        result = await fetch_timedtext_fallback(client, info, ["en"], str(tmp_path), None)

    assert result is None
    assert requested_urls == ["https://93.184.216.34/subs.vtt"]


@pytest.mark.asyncio
async def test_list_subtitles_accepts_schemeless_youtube_urls():
    seen_urls: list[str] = []

    def _fake_validate(url: str, **_):
        seen_urls.append(url)
        return url

    with (
        patch("app.routers.subtitles.validate_remote_url", side_effect=_fake_validate),
        patch(
            "app.services.subtitles.extract_info_sync",
            return_value=({"is_live": False, "subtitles": {}, "automatic_captions": {}}, "tv,web", False),
        ),
    ):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            for raw in (
                "www.youtube.com/watch?v=c3UxtkifG0E",
                "youtube.com/watch?v=c3UxtkifG0E",
                "youtu.be/c3UxtkifG0E",
                "//www.youtube.com/watch?v=c3UxtkifG0E",
            ):
                res = await client.get(
                    "/list-subtitles",
                    params={"url": raw},
                    headers={"X-API-Key": TEST_API_KEY},
                )
                assert res.status_code == 200, (raw, res.text)

    assert seen_urls == [
        "https://www.youtube.com/watch?v=c3UxtkifG0E",
        "https://youtube.com/watch?v=c3UxtkifG0E",
        "https://youtu.be/c3UxtkifG0E",
        "https://www.youtube.com/watch?v=c3UxtkifG0E",
    ]


@pytest.mark.asyncio
async def test_list_subtitles_still_rejects_non_http_and_invalid_urls():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for bad in ("file:///etc/passwd", "ftp://youtube.com/watch?v=abc", "foo.bar:payload", "not a url"):
            res = await client.get(
                "/list-subtitles",
                params={"url": bad},
                headers={"X-API-Key": TEST_API_KEY},
            )
            assert res.status_code == 400, (bad, res.text)
