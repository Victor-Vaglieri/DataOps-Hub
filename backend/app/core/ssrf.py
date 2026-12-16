"""Anti-SSRF URL validation and DNS-rebinding-safe REST HTTP client."""

from __future__ import annotations

import ipaddress
import socket
import time
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

FIVE_MB = 5 * 1024 * 1024
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 15.0
DEFAULT_TOTAL_TIMEOUT = 20.0
DEFAULT_MAX_REDIRECTS = 3

_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_ALLOWED_CONTENT_TYPES = frozenset({"application/json", "text/csv"})
_FORBIDDEN_TCP_HOST_CHARS = frozenset(
    {" ", "\t", "\r", "\n", "\x00", ",", "@", "/", "\\", "?", "#", "'", '"', "="}
)
# Strict allowlist of non-sensitive headers permitted across cross-origin redirects.
# Every credential or custom header (Authorization, Cookie, X-API-Key, X-Auth-Token, etc.) is dropped.
_CROSS_ORIGIN_SAFE_HEADERS = frozenset(
    {
        "accept",
        "accept-encoding",
        "accept-language",
        "user-agent",
        "cache-control",
        "pragma",
    }
)


class SSRFBlockedError(ValueError):
    """Raised when a REST target URL, IP, redirect, content-type, or payload size violates SSRF policy."""


@dataclass(frozen=True, slots=True)
class ValidatedRestTarget:
    """Result of SSRF URL validation and DNS resolution."""

    url: str
    scheme: str
    hostname: str
    port: int
    resolved_ips: tuple[str, ...]
    primary_ip: str


@dataclass(frozen=True, slots=True)
class ValidatedTcpTarget:
    """Result of SSRF TCP target validation and DNS resolution."""

    hostname: str
    port: int
    resolved_ips: tuple[str, ...]
    primary_ip: str


@dataclass(frozen=True, slots=True)
class SafeRestResponse:
    """Sanitized response payload returned by safe_fetch_rest."""

    url: str
    final_url: str
    status_code: int
    content_type: str
    headers: dict[str, str]
    content: bytes
    size_bytes: int
    redirect_hops: int
    resolved_ip: str


def _unwrap_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def _assert_global_ip(ip_str: str) -> str:
    try:
        parsed_ip = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise SSRFBlockedError(f"Invalid IP address resolved: '{ip_str}'.") from exc

    effective = _unwrap_ip(parsed_ip)
    if (
        not effective.is_global
        or effective.is_private
        or effective.is_loopback
        or effective.is_link_local
        or effective.is_multicast
        or effective.is_reserved
        or effective.is_unspecified
        or (isinstance(effective, ipaddress.IPv4Address) and effective in _CGNAT_NETWORK)
    ):
        raise SSRFBlockedError(f"Blocked non-global target IP '{ip_str}'.")

    if isinstance(effective, ipaddress.IPv6Address):
        if effective.sixtofour is not None and not effective.sixtofour.is_global:
            raise SSRFBlockedError(f"Blocked non-global 6to4 IPv6 target '{ip_str}'.")
        if effective.teredo is not None and not effective.teredo[1].is_global:
            raise SSRFBlockedError(f"Blocked non-global Teredo IPv6 target '{ip_str}'.")

    return str(parsed_ip)


def _resolve_dns_with_timeout(
    hostname: str,
    port: int,
    dns_timeout_s: float | None,
) -> list[tuple[Any, ...]]:
    """Resolve DNS respecting an optional wall-clock timeout without blocking on thread shutdown."""
    if dns_timeout_s is None:
        return list(socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM))

    if dns_timeout_s <= 0:
        raise httpx.TimeoutException(f"DNS resolution for '{hostname}' exceeded total wall-clock timeout.")

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(lambda: socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM))
    try:
        return list(future.result(timeout=dns_timeout_s))
    except FuturesTimeoutError as exc:
        future.cancel()
        raise httpx.TimeoutException(
            f"DNS resolution for '{hostname}' exceeded total wall-clock timeout ({dns_timeout_s:.2f}s)."
        ) from exc
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def validate_rest_url(
    url: str,
    *,
    allow_http: bool = False,
    allowed_ports: Collection[int] | None = None,
    dns_timeout_s: float | None = None,
) -> ValidatedRestTarget:
    """Validate scheme, absence of URL credentials, port allowlist, and global DNS resolution."""
    if not isinstance(url, str) or not url.strip():
        raise SSRFBlockedError("URL must be a non-empty string.")

    cleaned_url = url.strip()
    if any(ch in cleaned_url for ch in ("\r", "\n", "\x00")):
        raise SSRFBlockedError("URL contains forbidden control characters.")

    parsed = urlsplit(cleaned_url)
    scheme = parsed.scheme.lower()
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    if scheme not in allowed_schemes:
        raise SSRFBlockedError(f"URL scheme '{scheme or '<empty>'}' is not allowed.")

    if not parsed.netloc or not parsed.hostname:
        raise SSRFBlockedError("URL must contain a valid hostname.")

    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SSRFBlockedError("Embedded credentials (userinfo) in URL are forbidden.")

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise SSRFBlockedError("URL specifies an invalid port.") from exc

    default_port = 443 if scheme == "https" else 80
    effective_port = explicit_port if explicit_port is not None else default_port

    if allowed_ports is not None:
        valid_ports = set(allowed_ports)
    else:
        valid_ports = {443} if scheme == "https" else {80}

    if effective_port not in valid_ports:
        raise SSRFBlockedError(f"Port {effective_port} is not in allowed ports {sorted(valid_ports)}.")

    hostname = parsed.hostname.strip().lower().rstrip(".")
    if not hostname:
        raise SSRFBlockedError("URL hostname must not be empty.")
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise SSRFBlockedError("Localhost targets are forbidden.")

    # Direct IP literal check before DNS lookup
    resolved_ips: list[str] = []
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        try:
            addrinfos = _resolve_dns_with_timeout(hostname, effective_port, dns_timeout_s)
        except OSError as exc:
            raise SSRFBlockedError(f"Unable to resolve hostname '{hostname}'.") from exc

        if not addrinfos:
            raise SSRFBlockedError(f"Hostname '{hostname}' resolved to no addresses.") from None

        seen_ips: set[str] = set()
        for info in addrinfos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            ip_candidate = str(sockaddr[0]).split("%", 1)[0]
            validated_ip = _assert_global_ip(ip_candidate)
            if validated_ip not in seen_ips:
                seen_ips.add(validated_ip)
                resolved_ips.append(validated_ip)
    else:
        resolved_ips.append(_assert_global_ip(hostname))

    if not resolved_ips:
        raise SSRFBlockedError(f"No valid global IP addresses resolved for '{hostname}'.")

    return ValidatedRestTarget(
        url=cleaned_url,
        scheme=scheme,
        hostname=hostname,
        port=effective_port,
        resolved_ips=tuple(resolved_ips),
        primary_ip=resolved_ips[0],
    )


def validate_tcp_target(
    host: str,
    port: int,
    *,
    allowed_ports: Collection[int] | None = None,
    dns_timeout_s: float | None = DEFAULT_CONNECT_TIMEOUT,
) -> ValidatedTcpTarget:
    """Validate TCP host/port against SSRF, libpq host-string injection, and DNS rebinding."""
    if not isinstance(host, str) or not host.strip() or len(host) > 255:
        raise SSRFBlockedError("Host TCP deve ser uma string não vazia de até 255 caracteres.")

    if any(ord(ch) < 32 or ord(ch) == 127 or ch in _FORBIDDEN_TCP_HOST_CHARS for ch in host):
        raise SSRFBlockedError("Host TCP contém caracteres proibidos ou de controle.")

    hostname = host.strip().lower().rstrip(".")
    if not hostname or len(hostname) > 255:
        raise SSRFBlockedError("Host TCP inválido.")

    if "[" in hostname or "]" in hostname:
        if not (hostname.startswith("[") and hostname.endswith("]")):
            raise SSRFBlockedError("Uso inválido de colchetes no host TCP.")
        inner = hostname[1:-1]
        try:
            ipaddress.IPv6Address(inner)
        except ValueError as exc:
            raise SSRFBlockedError("Literal IPv6 entre colchetes inválido no host TCP.") from exc
        hostname = inner
    elif ":" in hostname:
        try:
            ipaddress.IPv6Address(hostname)
        except ValueError as exc:
            raise SSRFBlockedError("Caractere ':' é permitido apenas em literal IPv6 válido.") from exc

    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise SSRFBlockedError("Localhost targets are forbidden.")

    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise SSRFBlockedError("Porta TCP inválida (esperado inteiro entre 1 e 65535).")

    if allowed_ports is not None:
        valid_ports = set(allowed_ports)
        if port not in valid_ports:
            raise SSRFBlockedError(f"Port {port} is not in allowed ports {sorted(valid_ports)}.")

    resolved_ips: list[str] = []
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        try:
            addrinfos = _resolve_dns_with_timeout(hostname, port, dns_timeout_s)
        except httpx.TimeoutException as exc:
            raise TimeoutError(str(exc)) from exc
        except OSError as exc:
            raise SSRFBlockedError(f"Unable to resolve hostname '{hostname}'.") from exc

        if not addrinfos:
            raise SSRFBlockedError(f"Hostname '{hostname}' resolved to no addresses.") from None

        seen_ips: set[str] = set()
        for info in addrinfos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            ip_candidate = str(sockaddr[0]).split("%", 1)[0]
            validated_ip = _assert_global_ip(ip_candidate)
            if validated_ip not in seen_ips:
                seen_ips.add(validated_ip)
                resolved_ips.append(validated_ip)
    else:
        resolved_ips.append(_assert_global_ip(hostname))

    if not resolved_ips:
        raise SSRFBlockedError(f"No valid global IP addresses resolved for '{hostname}'.")

    return ValidatedTcpTarget(
        hostname=hostname,
        port=port,
        resolved_ips=tuple(resolved_ips),
        primary_ip=resolved_ips[0],
    )


def _build_pinned_request_url(logical_url: str, target: ValidatedRestTarget) -> str:
    """Rewrite URL authority to the validated IP to prevent DNS rebinding (TOCTOU)."""
    parsed = urlsplit(logical_url)
    ip_obj = ipaddress.ip_address(target.primary_ip)
    ip_host = f"[{target.primary_ip}]" if ip_obj.version == 6 else target.primary_ip
    default_port = 443 if target.scheme == "https" else 80
    netloc = ip_host if target.port == default_port else f"{ip_host}:{target.port}"
    return urlunsplit((target.scheme, netloc, parsed.path or "/", parsed.query, ""))


def _build_host_header(target: ValidatedRestTarget) -> str:
    default_port = 443 if target.scheme == "https" else 80
    host = f"[{target.hostname}]" if ":" in target.hostname else target.hostname
    return host if target.port == default_port else f"{host}:{target.port}"


def _validate_content_type(content_type_header: str) -> str:
    media_type = content_type_header.split(";", 1)[0].strip().lower()
    if not media_type:
        raise SSRFBlockedError("Response is missing Content-Type header.")
    if media_type in _ALLOWED_CONTENT_TYPES:
        return media_type
    raise SSRFBlockedError(
        f"Unsupported Content-Type '{media_type}'. Only application/json and text/csv are allowed."
    )


def _remaining_deadline(deadline: float, total_timeout_s: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise httpx.TimeoutException(
            f"REST request exceeded total wall-clock timeout ({total_timeout_s:.2f}s)."
        )
    return remaining


def _build_hop_timeout(connect_timeout: float, read_timeout: float, remaining: float) -> httpx.Timeout:
    bounded_connect = min(connect_timeout, remaining)
    bounded_read = min(read_timeout, remaining)
    return httpx.Timeout(
        connect=bounded_connect,
        read=bounded_read,
        write=bounded_connect,
        pool=bounded_connect,
    )


def safe_fetch_rest(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    allow_http: bool = False,
    allowed_ports: Collection[int] | None = None,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    max_bytes: int = FIVE_MB,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    read_timeout: float = DEFAULT_READ_TIMEOUT,
    total_timeout_s: float = DEFAULT_TOTAL_TIMEOUT,
) -> SafeRestResponse:
    """Fetch a REST endpoint with SSRF validation, IP pinning, redirect revalidation, and wall-clock cap."""
    if total_timeout_s <= 0:
        raise ValueError("total_timeout_s must be strictly positive.")

    normalized_method = method.strip().upper() or "GET"
    if normalized_method not in {"GET", "HEAD"}:
        raise SSRFBlockedError(f"HTTP method '{normalized_method}' is not permitted for REST connector.")

    deadline = time.monotonic() + total_timeout_s
    remaining = _remaining_deadline(deadline, total_timeout_s)
    target = validate_rest_url(
        url,
        allow_http=allow_http,
        allowed_ports=allowed_ports,
        dns_timeout_s=remaining,
    )
    current_url = target.url
    request_headers = dict(headers or {})

    remaining = _remaining_deadline(deadline, total_timeout_s)
    initial_timeout = _build_hop_timeout(connect_timeout, read_timeout, remaining)

    hops = 0
    with httpx.Client(follow_redirects=False, timeout=initial_timeout) as client:
        while True:
            remaining = _remaining_deadline(deadline, total_timeout_s)
            hop_timeout = _build_hop_timeout(connect_timeout, read_timeout, remaining)

            pinned_url = _build_pinned_request_url(current_url, target)
            hop_headers = dict(request_headers)
            hop_headers["Host"] = _build_host_header(target)
            extensions: dict[str, object] = {}
            if target.scheme == "https":
                extensions["sni_hostname"] = target.hostname

            with client.stream(
                normalized_method,
                pinned_url,
                headers=hop_headers,
                extensions=extensions,
                timeout=hop_timeout,
            ) as response:
                if response.status_code in _REDIRECT_STATUS_CODES:
                    location = response.headers.get("location")
                    if not location:
                        raise SSRFBlockedError("Redirect response missing Location header.")
                    if hops >= max_redirects:
                        raise SSRFBlockedError(f"Exceeded maximum allowed redirect hops ({max_redirects}).")

                    next_url = urljoin(current_url, location.strip())
                    remaining = _remaining_deadline(deadline, total_timeout_s)
                    next_target = validate_rest_url(
                        next_url,
                        allow_http=allow_http,
                        allowed_ports=allowed_ports,
                        dns_timeout_s=remaining,
                    )
                    _remaining_deadline(deadline, total_timeout_s)

                    # Strict allowlist on cross-origin redirect: strip Authorization, Cookie,
                    # X-API-Key, X-Auth-Token, and ALL custom credential headers automatically.
                    if (next_target.scheme, next_target.hostname, next_target.port) != (
                        target.scheme,
                        target.hostname,
                        target.port,
                    ):
                        request_headers = {
                            k: v
                            for k, v in request_headers.items()
                            if k.lower() in _CROSS_ORIGIN_SAFE_HEADERS
                        }

                    hops += 1
                    current_url = next_target.url
                    target = next_target
                    continue

                content_type_header = response.headers.get("content-type", "")
                media_type = _validate_content_type(content_type_header)

                content_length_raw = response.headers.get("content-length")
                if content_length_raw is not None:
                    try:
                        declared_length = int(content_length_raw.strip())
                    except ValueError as exc:
                        raise SSRFBlockedError("Invalid Content-Length header in REST response.") from exc
                    if declared_length > max_bytes:
                        raise SSRFBlockedError(
                            f"REST response Content-Length ({declared_length} bytes) exceeds limit of "
                            f"{max_bytes} bytes."
                        )

                buffer = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() > deadline:
                        raise httpx.TimeoutException(
                            f"REST streaming response exceeded total wall-clock timeout "
                            f"({total_timeout_s:.2f}s)."
                        )
                    if not chunk:
                        continue
                    if len(buffer) + len(chunk) > max_bytes:
                        raise SSRFBlockedError(
                            f"REST response stream exceeded maximum allowed size ({max_bytes} bytes)."
                        )
                    buffer.extend(chunk)

                if time.monotonic() > deadline:
                    raise httpx.TimeoutException(
                        f"REST request exceeded total wall-clock timeout ({total_timeout_s:.2f}s)."
                    )

                raw_content = bytes(buffer)
                return SafeRestResponse(
                    url=url,
                    final_url=current_url,
                    status_code=response.status_code,
                    content_type=media_type,
                    headers=dict(response.headers),
                    content=raw_content,
                    size_bytes=len(raw_content),
                    redirect_hops=hops,
                    resolved_ip=target.primary_ip,
                )
