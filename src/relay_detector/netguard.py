"""Outbound target guard — SSRF + DNS-rebinding protection.

The web service accepts a user-supplied ``base_url`` and sends real HTTP
requests to it.  Without a guard this is a textbook SSRF proxy: an attacker
could point it at localhost, RFC1918 services, cloud metadata endpoints
(169.254.169.254) or rebind a public hostname to a private IP between the
DNS check and the TCP connect.

Design:

1. ``validate_target_url`` is called at submission time.  It validates the URL
   shape (http/https, no userinfo, no fragment, sane length) and resolves the
   hostname, rejecting any address that is not globally routable.
2. At connect time, ``GuardedAsyncBackend`` resolves the host again, checks
   every returned IP against the same policy and opens the TCP connection to
   the *validated* IP literal.  Because the socket is opened to the already
   checked IP (not the hostname), a DNS response that flips to a private
   address after the check cannot redirect the connection.  TLS SNI /
   certificate verification still use the original hostname (httpcore passes
   it separately to ``start_ssl``).
3. Redirects are never followed (``follow_redirects=False``), so a 3xx
   response cannot bounce the request to an internal address.
4. Environment proxy variables are ignored (``trust_env=False``) so a proxy
   cannot bypass the connect-time check.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx


class UnsafeTargetError(ValueError):
    """Raised when an outbound URL resolves to or targets a forbidden address."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


# Hostnames that are never acceptable, checked before DNS as a fast path.
_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "instance-data.ec2.internal",
}
_BLOCKED_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".home.arpa",
)

# Explicit networks in addition to Python's is_global check.  Keeping the list
# local makes the policy obvious and independent of Python version quirks.
_BLOCKED_IPV4 = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "255.255.255.255/32",
    )
)
_BLOCKED_IPV6 = tuple(
    ipaddress.ip_network(n)
    for n in (
        "::/128",
        "::1/128",
        "64:ff9b::/96",
        "64:ff9b:1::/48",
        "100::/64",
        "2001:db8::/32",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
)


@dataclass(frozen=True)
class ResolvedTarget:
    host: str
    port: int
    ips: tuple[str, ...]


def _normalize_hostname(host: str) -> str:
    host = host.strip().rstrip(".")
    if not host:
        raise UnsafeTargetError("invalid_url", "URL host is empty")
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in host):
        raise UnsafeTargetError("invalid_url", "URL host contains control characters")
    if "%" in host:
        raise UnsafeTargetError("invalid_url", "IPv6 zone identifiers are not allowed")
    try:
        # IDNA-encode internationalised domain names; ASCII hosts are returned
        # unchanged (lowercased).
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise UnsafeTargetError("invalid_url", "URL host is not a valid domain") from exc
    if len(host) > 253 or ".." in host:
        raise UnsafeTargetError("invalid_url", "URL host is not a valid domain")
    return host


def is_forbidden_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True when *addr* is loopback/private/link-local/reserved/etc."""
    if isinstance(addr, ipaddress.IPv6Address):
        # Embedded IPv4 forms (IPv4-mapped, 6to4, Teredo) inherit their
        # embedded address' policy, including the IPv4-mapped representation
        # of 127.0.0.1 or 169.254.169.254.
        if addr.ipv4_mapped is not None and is_forbidden_ip(addr.ipv4_mapped):
            return True
        if addr.sixtofour is not None and is_forbidden_ip(addr.sixtofour):
            return True
        if addr.teredo is not None:
            server, client = addr.teredo
            if is_forbidden_ip(server) or is_forbidden_ip(client):
                return True
        if any(addr in net for net in _BLOCKED_IPV6):
            return True
    else:
        if any(addr in net for net in _BLOCKED_IPV4):
            return True

    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return True
    return not addr.is_global


def strip_brackets(host: str) -> str:
    if host.startswith("[") and host.endswith("]"):
        return host[1:-1]
    return host


def parse_http_url(url: str, *, max_length: int = 2048) -> tuple[str, str, int]:
    """Validate URL shape and return ``(scheme, host, port)``.

    Rejects non-http(s) schemes, embedded credentials, fragments, whitespace and
    malformed ports.  Query strings are tolerated at parse time (the web layer
    strips them before persisting a report) but userinfo is always rejected so
    credentials never end up in logs or reports.
    """
    if not isinstance(url, str):
        raise UnsafeTargetError("invalid_url", "URL must be a string")
    url = url.strip()
    if not url or len(url) > max_length:
        raise UnsafeTargetError("invalid_url", "URL is empty or too long")
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in url):
        raise UnsafeTargetError("invalid_url", "URL contains whitespace/control characters")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise UnsafeTargetError("invalid_url", "URL is malformed") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise UnsafeTargetError("invalid_scheme", "URL must start with http:// or https://")
    if parts.username is not None or parts.password is not None:
        raise UnsafeTargetError("invalid_url", "URL must not contain embedded credentials")
    if parts.fragment:
        raise UnsafeTargetError("invalid_url", "URL must not contain a fragment")
    host = parts.hostname
    if not host:
        raise UnsafeTargetError("invalid_url", "URL is missing a host")
    host = _normalize_hostname(strip_brackets(host))
    try:
        port = parts.port
    except ValueError as exc:
        raise UnsafeTargetError("invalid_url", "URL port is invalid") from exc
    if port is None:
        port = 443 if scheme == "https" else 80
    if not (1 <= port <= 65535):
        raise UnsafeTargetError("invalid_url", "URL port is out of range")
    return scheme, host, port


def _check_hostname_blocklist(host: str) -> None:
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise UnsafeTargetError(
            "blocked_host", "Local, private or metadata hostnames are not allowed"
        )
    # Single-label names (e.g. "redis", "intranet") only resolve via local
    # search domains and can never be a public relay endpoint.
    if "." not in host:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise UnsafeTargetError(
                "blocked_host", "Single-label hostnames are not allowed"
            ) from None


def _resolve_sync(host: str, port: int) -> list[tuple[int, str]]:
    """Resolve host to unique (family, ip) pairs using the system resolver."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeTargetError("dns_failed", "DNS resolution failed") from exc
    out: list[tuple[int, str]] = []
    seen: set[str] = set()
    for family, _type, _proto, _canon, sockaddr in infos:
        if family not in (socket.AF_INET, socket.AF_INET6):
            continue
        ip_text = sockaddr[0]
        # Strip IPv6 scope ids if the resolver returned one.
        ip_text = ip_text.split("%", 1)[0]
        if ip_text in seen:
            continue
        seen.add(ip_text)
        out.append((family, ip_text))
    if not out:
        raise UnsafeTargetError("dns_failed", "DNS resolution returned no addresses")
    return out


async def resolve_and_validate(host: str, port: int) -> ResolvedTarget:
    """Resolve *host* and ensure every returned IP is globally routable."""
    host = _normalize_hostname(strip_brackets(host))
    _check_hostname_blocklist(host)

    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if is_forbidden_ip(literal):
            raise UnsafeTargetError(
                "blocked_ip", "Target IP is loopback, private, link-local or reserved"
            )
        return ResolvedTarget(host=host, port=port, ips=(str(literal),))

    loop = asyncio.get_running_loop()
    resolved = await loop.run_in_executor(None, _resolve_sync, host, port)
    ips: list[str] = []
    for _family, ip_text in resolved:
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError as exc:
            raise UnsafeTargetError("dns_failed", "Resolver returned an invalid address") from exc
        if is_forbidden_ip(ip):
            raise UnsafeTargetError(
                "blocked_ip",
                f"Target resolves to a non-public address ({ip_text})",
            )
        ips.append(str(ip))
    if not ips:
        raise UnsafeTargetError("dns_failed", "DNS resolution returned no usable addresses")
    return ResolvedTarget(host=host, port=port, ips=tuple(ips))


async def validate_target_url(url: str) -> ResolvedTarget:
    """Full pre-flight URL validation for submission-time checks."""
    _scheme, host, port = parse_http_url(url)
    return await resolve_and_validate(host, port)


def redact_url(url: str) -> str:
    """Return a safe display/storage form: no userinfo, query or fragment."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    host = parts.hostname or ""
    if not host:
        return ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = host
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    path = parts.path.rstrip("/") if parts.path and parts.path != "/" else ""
    return f"{parts.scheme}://{netloc}{path}"


class GuardedAsyncBackend(httpcore.AnyIOBackend):
    """httpcore network backend that pins connections to validated IPs."""

    async def connect_tcp(  # type: ignore[override]
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ):
        try:
            target = await resolve_and_validate(host, port)
        except UnsafeTargetError as exc:
            raise httpcore.ConnectError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 — resolver failure => connection failure
            raise httpcore.ConnectError(f"target resolution failed: {exc}") from exc

        last_error: Exception | None = None
        for ip_text in target.ips:
            try:
                # Connect to the IP literal we just validated. anyio resolves
                # IP literals without issuing another DNS lookup, so a
                # rebinding DNS answer cannot swap the destination.
                return await super().connect_tcp(
                    ip_text,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:  # noqa: BLE001 — try next address
                last_error = exc
        if last_error is not None:
            raise last_error
        raise httpcore.ConnectError("no validated address available")


class GuardedAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    """httpx transport wired to :class:`GuardedAsyncBackend`."""

    def __init__(
        self,
        *,
        verify: Any = True,
        cert: Any = None,
        trust_env: bool = False,
        http1: bool = True,
        http2: bool = False,
        limits: httpx.Limits | None = None,
        retries: int = 0,
        socket_options: Any = None,
    ) -> None:
        limits = limits or httpx.Limits(
            max_connections=20,
            max_keepalive_connections=10,
            keepalive_expiry=5.0,
        )
        ssl_context = httpx.create_ssl_context(verify=verify, cert=cert, trust_env=trust_env)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=http1,
            http2=http2,
            retries=retries,
            network_backend=GuardedAsyncBackend(),
            socket_options=socket_options,
        )


def safe_async_client(**kwargs: Any) -> httpx.AsyncClient:
    """Create an httpx AsyncClient that enforces the outbound target policy.

    Redirects are disabled and environment proxies are ignored.  The transport
    argument is passed as a normal constructor kwarg so test suites that patch
    ``httpx.AsyncClient.__init__`` (e.g. to inject an httpx.MockTransport or
    respx) can still intercept requests.
    """
    kwargs.setdefault("timeout", 30.0)
    kwargs.setdefault("follow_redirects", False)
    kwargs.setdefault("trust_env", False)
    if "transport" not in kwargs:
        kwargs["transport"] = GuardedAsyncHTTPTransport(trust_env=False)
    return httpx.AsyncClient(**kwargs)
