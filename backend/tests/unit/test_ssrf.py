"""Unit tests for Slice 2 anti-SSRF URL validation and protected REST client."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import socket
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

FIVE_MB = 5 * 1024 * 1024
PUBLIC_IP = "93.184.216.34"
PUBLIC_IP_ALT = "93.184.216.35"


def _make_addrinfo(ip_str: str, port: int = 443) -> tuple[Any, ...]:
    """Construct a socket.getaddrinfo-compatible entry for an IPv4 or IPv6 address."""
    ip_obj = ipaddress.ip_address(ip_str)
    if ip_obj.version == 4:
        return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip_str, port))
    return (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip_str, port, 0, 0))


def _mock_dns(
    monkeypatch: pytest.MonkeyPatch,
    host_map: dict[str, list[str]],
) -> None:
    """Replace socket.getaddrinfo deterministically without real network DNS lookups."""

    def _fake_getaddrinfo(
        host: str,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[tuple[Any, ...]]:
        normalized_host = str(host).strip("[]").lower()
        resolved_port = int(port) if isinstance(port, (int, str)) and str(port).isdigit() else 443

        if normalized_host in host_map:
            ips = host_map[normalized_host]
            if not ips:
                raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
            return [_make_addrinfo(ip, resolved_port) for ip in ips]

        # If caller passes an IP literal directly, resolve it directly without network.
        try:
            ipaddress.ip_address(normalized_host)
        except ValueError as exc:
            raise socket.gaierror(socket.EAI_NONAME, f"Unmocked host: {normalized_host}") from exc
        return [_make_addrinfo(normalized_host, resolved_port)]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


def _patch_httpx_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    """Inject httpx.MockTransport into httpx.Client and httpx.AsyncClient."""
    real_client = httpx.Client
    real_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def _client_factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    def _async_client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _client_factory)
    monkeypatch.setattr(httpx, "AsyncClient", _async_client_factory)


def _call_safe_fetch(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Invoke safe_fetch_rest whether implemented as sync or async."""
    if inspect.iscoroutinefunction(fn):
        return asyncio.run(fn(*args, **kwargs))
    return fn(*args, **kwargs)


class _ChunkedByteStream(httpx.SyncByteStream):
    """Streaming response body that tracks how many chunks were consumed."""

    def __init__(self, chunk_size: int, total_chunks: int) -> None:
        self._chunk = b"a" * chunk_size
        self._total_chunks = total_chunks
        self.chunks_yielded = 0

    def __iter__(self) -> Iterator[bytes]:
        for _ in range(self._total_chunks):
            self.chunks_yielded += 1
            yield self._chunk


class TestValidateRestUrl:
    """Verify validate_rest_url enforces HTTPS, port allowlists, no URL credentials, and global IPs."""

    def test_accepts_public_https_url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.core.ssrf import validate_rest_url

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})
        result = validate_rest_url("https://api.example.com/v1/orders")
        assert result is None or isinstance(result, (str, tuple, list, dict, object))

    def test_rejects_http_by_default_and_allows_when_explicitly_enabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, validate_rest_url

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})

        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_rest_url("http://api.example.com/v1/orders")

        # Must succeed when allow_http=True and target resolves to a public IP.
        validate_rest_url("http://api.example.com/v1/orders", allow_http=True)

    @pytest.mark.parametrize(
        "bad_url",
        [
            "",
            "not-a-url",
            "/relative/path",
            "https:///missing-host",
            "file:///etc/passwd",
            "ftp://api.example.com/orders.csv",
            "gopher://127.0.0.1:6379/_INFO",
            "javascript:alert(1)",
            "data:text/plain;base64,SGVsbG8=",
        ],
    )
    def test_rejects_disallowed_or_malformed_schemes(
        self, monkeypatch: pytest.MonkeyPatch, bad_url: str
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, validate_rest_url

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})

        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_rest_url(bad_url)

    @pytest.mark.parametrize(
        "url_with_creds",
        [
            "https://user:pass@api.example.com/v1/orders",
            "https://admin@api.example.com/v1/orders",
            "https://:secret@api.example.com/v1/orders",
        ],
    )
    def test_rejects_embedded_credentials_in_url(
        self, monkeypatch: pytest.MonkeyPatch, url_with_creds: str
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, validate_rest_url

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})

        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_rest_url(url_with_creds)

    @pytest.mark.parametrize(
        "disallowed_port_url",
        [
            "https://api.example.com:8080/v1/orders",
            "https://api.example.com:22/",
            "https://api.example.com:5432/",
            "https://api.example.com:6379/",
            "https://api.example.com:80/v1/orders",
        ],
    )
    def test_rejects_disallowed_ports_and_respects_custom_allowlist(
        self, monkeypatch: pytest.MonkeyPatch, disallowed_port_url: str
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, validate_rest_url

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})

        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_rest_url(disallowed_port_url)

    def test_allows_explicit_custom_port_when_configured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.core.ssrf import validate_rest_url

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})
        validate_rest_url("https://api.example.com:8443/v1/orders", allowed_ports={443, 8443})

    @pytest.mark.parametrize(
        "internal_url",
        [
            "https://127.0.0.1/admin",
            "https://localhost/admin",
            "https://[::1]/admin",
            "https://10.0.0.1/internal",
            "https://172.16.0.1/internal",
            "https://192.168.1.1/router",
            "https://169.254.169.254/latest/meta-data/",
            "https://[fe80::1]/link-local",
            "https://100.64.0.1/cgnat",
            "https://0.0.0.0/",
            "https://[::ffff:127.0.0.1]/mapped-loopback",
            "https://[::ffff:169.254.169.254]/mapped-metadata",
        ],
    )
    def test_rejects_non_global_ip_literals_and_localhost(
        self, monkeypatch: pytest.MonkeyPatch, internal_url: str
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, validate_rest_url

        _mock_dns(monkeypatch, {"localhost": ["127.0.0.1", "::1"]})

        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_rest_url(internal_url)

    @pytest.mark.parametrize(
        "resolved_ip",
        [
            "127.0.0.1",
            "::1",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "fe80::1",
            "100.64.0.1",
            "0.0.0.0",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
        ],
    )
    def test_rejects_domain_whose_dns_resolves_to_internal_ip(
        self, monkeypatch: pytest.MonkeyPatch, resolved_ip: str
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, validate_rest_url

        _mock_dns(monkeypatch, {"rebind.attacker.example": [resolved_ip]})

        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_rest_url("https://rebind.attacker.example/v1/feed")

    def test_rejects_domain_when_any_dns_record_is_non_global(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.core.ssrf import SSRFBlockedError, validate_rest_url

        _mock_dns(monkeypatch, {"dual.attacker.example": [PUBLIC_IP, "10.0.0.1"]})

        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_rest_url("https://dual.attacker.example/v1/feed")

    def test_rejects_unresolvable_hostname(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.core.ssrf import SSRFBlockedError, validate_rest_url

        _mock_dns(monkeypatch, {"nonexistent.invalid": []})

        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_rest_url("https://nonexistent.invalid/v1/feed")


class TestSafeFetchRest:
    """Verify safe_fetch_rest blocks SSRF redirects, oversized streams (>5 MB), and bad Content-Types."""

    def test_allows_valid_json_and_csv_responses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.core.ssrf import safe_fetch_rest

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})

        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/orders.json":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    content=b'[{"order_id": "ORD-1", "amount": 100.0}]',
                )
            if request.url.path == "/v1/orders.csv":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/csv; charset=utf-8"},
                    content=b"order_id,amount\nORD-1,100.0\n",
                )
            return httpx.Response(404)

        _patch_httpx_transport(monkeypatch, _handler)

        json_result = _call_safe_fetch(safe_fetch_rest, "https://api.example.com/v1/orders.json")
        csv_result = _call_safe_fetch(safe_fetch_rest, "https://api.example.com/v1/orders.csv")

        assert json_result is not None
        assert csv_result is not None

    @pytest.mark.parametrize(
        "redirect_target",
        [
            "http://127.0.0.1/internal-secret",
            "https://127.0.0.1/internal-secret",
            "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
            "https://169.254.169.254/latest/meta-data/",
            "https://internal.evil.example/secret",
        ],
    )
    def test_blocks_302_redirect_to_internal_or_metadata_target(
        self, monkeypatch: pytest.MonkeyPatch, redirect_target: str
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, safe_fetch_rest

        _mock_dns(
            monkeypatch,
            {
                "api.example.com": [PUBLIC_IP],
                "internal.evil.example": ["10.0.0.5"],
            },
        )
        visited_urls: list[str] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            visited_urls.append(str(request.url))
            return httpx.Response(302, headers={"Location": redirect_target})

        _patch_httpx_transport(monkeypatch, _handler)

        with pytest.raises((SSRFBlockedError, ValueError)):
            _call_safe_fetch(safe_fetch_rest, "https://api.example.com/v1/redirect-trap")

        assert len(visited_urls) == 1, (
            "safe_fetch_rest must block the redirect before contacting internal host; "
            f"visited: {visited_urls}"
        )

    def test_allows_up_to_3_public_redirects_and_rejects_excessive_hops(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, safe_fetch_rest

        _mock_dns(
            monkeypatch,
            {
                "api.example.com": [PUBLIC_IP],
                "cdn.example.com": [PUBLIC_IP_ALT],
            },
        )

        def _handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            # Valid 2-hop chain: /hop1 -> /hop2 -> /final
            if path == "/hop1":
                return httpx.Response(302, headers={"Location": "https://cdn.example.com/hop2"})
            if path == "/hop2":
                return httpx.Response(302, headers={"Location": "https://api.example.com/final"})
            if path == "/final":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "application/json"},
                    content=b'{"ok": true}',
                )

            # Excessive 4-hop chain: /loop0 -> /loop1 -> /loop2 -> /loop3 -> /loop4
            if path.startswith("/loop"):
                step = int(path.removeprefix("/loop"))
                if step < 4:
                    return httpx.Response(
                        302, headers={"Location": f"https://api.example.com/loop{step + 1}"}
                    )
                return httpx.Response(
                    200,
                    headers={"Content-Type": "application/json"},
                    content=b'{"should_not_reach": true}',
                )
            return httpx.Response(404)

        _patch_httpx_transport(monkeypatch, _handler)

        ok_result = _call_safe_fetch(safe_fetch_rest, "https://api.example.com/hop1")
        assert ok_result is not None

        with pytest.raises((SSRFBlockedError, ValueError, httpx.TooManyRedirects)):
            _call_safe_fetch(safe_fetch_rest, "https://api.example.com/loop0")

    def test_rejects_response_exceeding_5mb_via_streaming(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.core.ssrf import SSRFBlockedError, safe_fetch_rest

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})
        # 8 chunks x 1 MB = 8 MB without Content-Length header; must abort past 5 MB.
        stream = _ChunkedByteStream(chunk_size=1024 * 1024, total_chunks=8)

        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/oversized-header":
                return httpx.Response(
                    200,
                    headers={
                        "Content-Type": "application/json",
                        "Content-Length": str(FIVE_MB + 1),
                    },
                    content=b"x" * 1024,
                )
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                stream=stream,
            )

        _patch_httpx_transport(monkeypatch, _handler)

        with pytest.raises((SSRFBlockedError, ValueError)):
            _call_safe_fetch(safe_fetch_rest, "https://api.example.com/v1/oversized-header")

        with pytest.raises((SSRFBlockedError, ValueError)):
            _call_safe_fetch(safe_fetch_rest, "https://api.example.com/v1/oversized-stream")

        assert stream.chunks_yielded < 8, (
            "Streaming size guard must abort reading as soon as 5 MB is exceeded "
            f"(yielded {stream.chunks_yielded}/8 chunks)."
        )

    @pytest.mark.parametrize(
        "bad_content_type",
        [
            "text/html",
            "text/html; charset=utf-8",
            "application/octet-stream",
            "image/png",
            "",
        ],
    )
    def test_rejects_unsupported_content_types(
        self, monkeypatch: pytest.MonkeyPatch, bad_content_type: str
    ) -> None:
        from app.core.ssrf import SSRFBlockedError, safe_fetch_rest

        _mock_dns(monkeypatch, {"api.example.com": [PUBLIC_IP]})

        def _handler(request: httpx.Request) -> httpx.Response:
            headers = {"Content-Type": bad_content_type} if bad_content_type else {}
            return httpx.Response(200, headers=headers, content=b"<html>forbidden</html>")

        _patch_httpx_transport(monkeypatch, _handler)

        with pytest.raises((SSRFBlockedError, ValueError)):
            _call_safe_fetch(safe_fetch_rest, "https://api.example.com/v1/bad-type")
