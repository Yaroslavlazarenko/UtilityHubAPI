"""URL validation helpers to prevent Server-Side Request Forgery (SSRF)."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx


class UnsafeURLError(ValueError):
    """Raised when a URL fails scheme or destination IP safety checks."""


def _is_public_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_global and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_remote_url(url: str, *, allow_private: bool = False) -> str:
    """Validate that a URL uses http/https and does not target private/internal hosts."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)

    if parsed.scheme.lower() not in ("http", "https"):
        raise UnsafeURLError("Only http and https URLs are allowed.")
    if not parsed.hostname:
        raise UnsafeURLError("URL must include a valid hostname.")
    if parsed.username or parsed.password:
        raise UnsafeURLError("URLs with embedded credentials are not allowed.")

    if allow_private:
        return cleaned

    host = parsed.hostname.strip("[]")
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise UnsafeURLError(f"Could not resolve hostname: {host}") from exc
        if not infos:
            raise UnsafeURLError(f"Could not resolve hostname: {host}")
        for info in infos:
            resolved_ip = ipaddress.ip_address(info[4][0])
            if not _is_public_ip(resolved_ip):
                raise UnsafeURLError("Access to private or internal network addresses is not allowed.")
    else:
        if not _is_public_ip(ip_obj):
            raise UnsafeURLError("Access to private or internal network addresses is not allowed.")

    return cleaned


async def probe_remote_headers(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str],
    allow_private: bool = False,
    max_redirects: int = 5,
    timeout: float = 10.0,
) -> tuple[str, str]:
    """Fetch final URL and Content-Type MIME type while validating every redirect hop."""
    current_url = validate_remote_url(url, allow_private=allow_private)

    for _ in range(max_redirects + 1):
        response = await client.head(
            current_url,
            headers=headers,
            timeout=timeout,
            follow_redirects=False,
        )
        if response.status_code in (301, 302, 303, 307, 308) and "location" in response.headers:
            next_url = urljoin(current_url, response.headers["location"])
            current_url = validate_remote_url(next_url, allow_private=allow_private)
            continue

        if response.status_code in (405, 501):
            async with client.stream(
                "GET",
                current_url,
                headers=headers,
                timeout=timeout,
                follow_redirects=False,
            ) as stream_response:
                if stream_response.status_code in (301, 302, 303, 307, 308) and "location" in stream_response.headers:
                    next_url = urljoin(current_url, stream_response.headers["location"])
                    current_url = validate_remote_url(next_url, allow_private=allow_private)
                    continue
                stream_response.raise_for_status()
                mime_type = stream_response.headers.get("Content-Type", "unknown").split(";")[0].strip()
                return url, mime_type

        response.raise_for_status()
        mime_type = response.headers.get("Content-Type", "unknown").split(";")[0].strip()
        return url, mime_type

    raise UnsafeURLError("Too many redirects.")
