"""SSRF / DNS-rebinding guard tests."""

from __future__ import annotations

import ipaddress
import socket

import httpcore
import httpx
import pytest

from relay_detector import netguard as ng


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "127.255.255.254",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.10",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fc00::1",
        "fd12:3456::1",
        "fe80::1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "64:ff9b::7f00:1",
        "2001:db8::1",
    ],
)
def test_forbidden_addresses_rejected(ip):
    assert ng.is_forbidden_ip(ipaddress.ip_address(ip)) is True


@pytest.mark.parametrize(
    "ip",
    ["1.1.1.1", "8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"],
)
def test_public_addresses_allowed(ip):
    assert ng.is_forbidden_ip(ipaddress.ip_address(ip)) is False


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com",
        "file:///etc/passwd",
        "http://user:pass@example.com",
        "http://example.com/#frag",
        "http://example.com:0",
        "http://example.com:70000",
        "http://exa mple.com",
        "http://example.com/\r\nX: y",
    ],
)
def test_parse_http_url_rejects_unsafe_shapes(url):
    with pytest.raises(ng.UnsafeTargetError):
        ng.parse_http_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8080",
        "http://metadata.google.internal/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://0/",
        "http://2130706433/",
        "http://169.254.169.254/",
        "http://10.0.0.1/",
    ],
)
@pytest.mark.asyncio
async def test_forbidden_targets_rejected_by_validation(url):
    with pytest.raises(ng.UnsafeTargetError):
        await ng.validate_target_url(url)


def test_parse_http_url_accepts_normal_url():
    assert ng.parse_http_url("https://relay.example.com/v1") == (
        "https",
        "relay.example.com",
        443,
    )


def test_validate_target_ip_literal_rejects_private():
    with pytest.raises(ng.UnsafeTargetError) as exc:
        import asyncio

        asyncio.run(ng.validate_target_url("http://169.254.169.254/latest/meta-data"))
    assert "blocked" in exc.value.code


@pytest.mark.asyncio
async def test_dns_mixed_public_private_is_rejected(monkeypatch):
    monkeypatch.setattr(
        ng,
        "_resolve_sync",
        lambda host, port: [
            (socket.AF_INET, "93.184.216.34"),
            (socket.AF_INET, "10.0.0.5"),
        ],
    )
    with pytest.raises(ng.UnsafeTargetError):
        await ng.resolve_and_validate("relay.example.com", 443)


@pytest.mark.asyncio
async def test_dns_public_is_accepted(monkeypatch):
    monkeypatch.setattr(
        ng, "_resolve_sync", lambda host, port: [(socket.AF_INET, "93.184.216.34")]
    )
    target = await ng.resolve_and_validate("relay.example.com", 443)
    assert target.ips == ("93.184.216.34",)


@pytest.mark.asyncio
async def test_connect_pins_to_validated_ip(monkeypatch):
    """The TCP connection must go to the resolved IP literal, not the hostname."""
    calls: list[str] = []

    async def fake_super(self, host, port, timeout=None, local_address=None, socket_options=None):
        calls.append(host)
        return object()

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", fake_super)
    monkeypatch.setattr(
        ng, "_resolve_sync", lambda host, port: [(socket.AF_INET, "93.184.216.34")]
    )
    backend = ng.GuardedAsyncBackend()
    await backend.connect_tcp("relay.example.com", 443)
    assert calls == ["93.184.216.34"]


@pytest.mark.asyncio
async def test_dns_rebinding_between_validation_and_connect_is_blocked(monkeypatch):
    """First resolution (submission check) is public; a rebinding resolver
    returns loopback at connect time. The connection must be refused."""
    answers = iter(
        [
            [(socket.AF_INET, "93.184.216.34")],
            [(socket.AF_INET, "127.0.0.1")],
        ]
    )
    monkeypatch.setattr(ng, "_resolve_sync", lambda host, port: next(answers))

    await ng.resolve_and_validate("rebind.example.com", 443)  # passes

    connected: list[str] = []

    async def fake_super(self, host, port, timeout=None, local_address=None, socket_options=None):
        connected.append(host)
        return object()

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", fake_super)
    backend = ng.GuardedAsyncBackend()
    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("rebind.example.com", 443)
    assert connected == []


def test_safe_client_defaults_disable_redirects_and_env_proxy():
    client = ng.safe_async_client(base_url="https://example.com")
    assert isinstance(client._transport, ng.GuardedAsyncHTTPTransport)
    assert client.follow_redirects is False
    assert client.trust_env is False
    assert isinstance(client._transport, httpx.AsyncHTTPTransport)
