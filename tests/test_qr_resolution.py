"""No test in this module connects to an external host."""

import asyncio
import socket
import ssl
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from homebox_companion.core.config import Settings
from server.api import qr
from server.dependencies import require_auth

PUBLIC = "93.184.216.34"
PUBLIC_V6 = "2606:4700:4700::1111"


def answers(*ips):
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]


@pytest.fixture
def resolver(monkeypatch):
    app = FastAPI()
    app.include_router(qr.router)
    app.dependency_overrides[require_auth] = lambda: None
    sent = []
    replies = []

    def receive(request):
        sent.append(request)
        return replies.pop(0)

    def transport(*, verify, trust_env, limits):
        assert verify.verify_mode == ssl.CERT_REQUIRED
        assert not trust_env and limits.max_keepalive_connections == 0
        return httpx.MockTransport(receive)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    lookup = AsyncMock(return_value=answers(PUBLIC))

    async def resolve(url="https://short.test/x", trusted="https://short.test, http://internal.test"):
        app.state.settings = Settings(_env_file=None, qr_trusted_shorteners=trusted)
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://app.test") as client:
            return await client.post(
                "/qr/resolve", json={"url": url}, headers={"Authorization": "Bearer dummy", "Cookie": "id=dummy"}
            )

    return resolve, lookup, sent, replies


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "169.254.169.254",
        "168.63.129.16",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "192.0.2.1",
        "::1",
        "::",
        "fe80::1",
        "fd00:ec2::254",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:8.8.8.8",
        "64:ff9b::1",
        "2002:7f00:1::1",
        "2001:db8::1",
    ],
)
async def test_special_addresses_never_connect(resolver, address):
    resolve, lookup, sent, _ = resolver
    for ips in [(address,), (PUBLIC, address), (address, PUBLIC_V6)]:
        lookup.return_value = answers(*ips)
        response = await resolve()
        assert response.status_code == 422
    assert not sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "",
        "file:///abc",
        "https://user:pass@short.test",
        "//short.test/path",
        "https://[fe80::1%25eth0]/",
        "https://short.test/" + ("x" * 4096),
        "http://short.test:bad",
    ],
)
async def test_invalid_input_never_resolves(resolver, url):
    resolve, lookup, sent, _ = resolver
    assert (await resolve(url)).status_code == 422
    assert not sent and not lookup.called


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_redirect_validates_dns_again_even_for_same_name(resolver, status):
    resolve, lookup, sent, replies = resolver
    lookup.side_effect = [answers(PUBLIC), answers("10.0.0.1")]
    replies.append(httpx.Response(status, headers={"location": "/other?token=secret"}))
    result = await resolve()
    assert result.status_code == 422 and "secret" not in result.text
    assert len(sent) == 1 and sent[0].url.host == PUBLIC


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["http://inventory.lan:7745/location/abc", "https://home.test/a/001"])
async def test_homebox_is_parse_only(resolver, target):
    resolve, lookup, sent, replies = resolver
    assert (await resolve(target, trusted="")).json() == {"resolved_url": target}
    assert not sent and not lookup.called
    replies.append(httpx.Response(302, headers={"location": target}))
    assert (await resolve()).json() == {"resolved_url": target}
    assert len(sent) == lookup.await_count == 1


@pytest.mark.asyncio
async def test_pinned_head_and_get_with_relative_redirect_and_no_credentials(resolver):
    resolve, lookup, sent, replies = resolver
    lookup.side_effect = [answers(PUBLIC, PUBLIC_V6), answers(PUBLIC_V6, PUBLIC)]
    replies.extend(
        [
            httpx.Response(405, headers={"set-cookie": "untrusted=1"}),
            httpx.Response(302, headers={"location": "next"}),
            httpx.Response(308, headers={"location": "//final.test/a/123"}),
        ]
    )
    result = await resolve()
    assert result.json() == {"resolved_url": "https://final.test/a/123"}
    assert [(r.method, r.url.host, r.url.path) for r in sent] == [
        ("HEAD", PUBLIC, "/x"),
        ("GET", PUBLIC, "/x"),
        ("HEAD", PUBLIC_V6, "/next"),
    ]
    for req, host in zip(sent, ["short.test"] * 3, strict=True):
        assert req.headers["host"] == req.extensions["sni_hostname"] == host
        assert not ({"cookie", "authorization", "proxy-authorization"} & set(req.headers))
    assert lookup.await_count == 2


@pytest.mark.asyncio
async def test_get_fallback_cannot_redirect_to_internal_host(resolver):
    resolve, lookup, sent, replies = resolver
    lookup.side_effect = [answers(PUBLIC), answers("169.254.169.254")]
    replies.extend([httpx.Response(405), httpx.Response(302, headers={"location": "http://internal.test/"})])
    assert (await resolve()).status_code == 422
    assert [r.method for r in sent] == ["HEAD", "GET"]


@pytest.mark.asyncio
async def test_total_timeout_includes_dns_and_redirects(resolver, monkeypatch):
    resolve, lookup, sent, replies = resolver
    replies.extend(httpx.Response(302, headers={"location": "/loop"}) for _ in range(11))
    assert (await resolve()).status_code == 422 and len(sent) == 11

    async def stall(*args, **kwargs):
        await asyncio.sleep(10)

    lookup.side_effect = stall
    monkeypatch.setattr(qr, "RESOLVE_TIMEOUT_SECONDS", 0.02)
    assert (await resolve()).status_code == 422
    assert len(sent) == 11


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["127.0.0.1", "[::1]", "169.254.169.254", "[::ffff:8.8.8.8]"])
async def test_literal_private_or_mapped_address_is_rejected_before_dns(resolver, host):
    resolve, lookup, sent, _ = resolver
    assert (await resolve(f"http://{host}/", f"http://{host}")).status_code == 422
    assert not sent and not lookup.called


@pytest.mark.asyncio
async def test_http_transport_connects_only_to_checked_ip_and_verifies_original_name(monkeypatch, tmp_path):
    """Exercise HTTPX and HTTPcore, substituting only the socket boundary."""
    from unittest.mock import MagicMock

    stream = MagicMock()
    stream.get_extra_info.return_value = None
    stream.start_tls = AsyncMock(return_value=stream)
    stream.write = AsyncMock()
    stream.aclose = AsyncMock()
    stream.read = AsyncMock(
        side_effect=[b"HTTP/1.1 302 Found\r\nLocation: http://home.lan/a/1\r\nContent-Length: 0\r\n\r\n"]
    )
    connect = AsyncMock(return_value=stream)
    monkeypatch.setattr("httpcore._backends.auto.AutoBackend.connect_tcp", connect)
    lookup = AsyncMock(return_value=answers(PUBLIC))
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    # Give this request a distinguishable one-root CA bundle.
    ca = httpx.create_ssl_context(trust_env=False).get_ca_certs(binary_form=True)[0]
    bundle = tmp_path / "ca.pem"
    bundle.write_text(ssl.DER_cert_to_PEM_cert(ca), encoding="ascii")
    monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
    monkeypatch.setenv("HTTPS_PROXY", "http://unused.test:3128")
    request = MagicMock()
    request.app.state.settings = Settings(_env_file=None, qr_trusted_shorteners="https://short.test")
    response = await qr.resolve_url(qr.ResolveRequest(url="https://short.test/label"), request)
    assert response.resolved_url == "http://home.lan/a/1"
    assert stream.start_tls.await_args is not None
    context = stream.start_tls.await_args.kwargs["ssl_context"]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.get_ca_certs(binary_form=True) == [ca]
    lookup.assert_awaited_once()
    connect.assert_awaited_once()
    assert connect.await_args and connect.await_args.kwargs["host"] == PUBLIC
    assert stream.start_tls.await_args.kwargs["server_hostname"] == "short.test"
    assert stream.start_tls.await_args.kwargs["ssl_context"].check_hostname
    assert b"Host: short.test" in stream.write.await_args_list[0].args[0]
    stream.aclose.assert_awaited()


def test_shortener_environment(monkeypatch):
    monkeypatch.delenv("HBC_QR_TRUSTED_SHORTENERS", raising=False)
    assert not Settings(_env_file=None).qr_shortener_origins
    monkeypatch.setenv("HBC_QR_TRUSTED_SHORTENERS", "https://LINKS.test:443/, http://kutt:3000")
    assert Settings(_env_file=None).qr_shortener_origins == {("https", b"links.test", None), ("http", b"kutt", 3000)}


@pytest.mark.parametrize(
    "entry",
    [
        "*",
        "https://*.test",
        "ftp://kutt",
        "http://kutt/path",
        "https://kutt/..",
        "https://u:p@kutt",
        "http://kutt?x",
        "http://kutt#x",
        "http://kutt:0",
        "http://kutt:-1",
        "https://kutt:65536",
        "https://kutt:4_43",
        "https://kutt:+443",
        "https://[fd00::1]:+443",
    ],
)
def test_invalid_shortener_config(entry):
    with pytest.raises(ValueError):
        Settings(_env_file=None, qr_trusted_shorteners=entry)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://short.test/x",
        "http://kutt:3000/x",
        "http://short.test/x",
        "https://sub.short.test/x",
        "https://short.test:8443/x",
    ],
)
async def test_exact_origins_required_before_dns(resolver, url):
    resolve, lookup, sent, _ = resolver
    assert (await resolve(url, "")).status_code == 403
    if url != "https://short.test/x":
        assert (await resolve(url, "https://short.test")).status_code == 403
    assert not lookup.called and not sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("origin", "ip"),
    [
        ("http://kutt:3000", "172.18.0.7"),
        ("https://links.home.lan", "10.0.1.4"),
        ("http://192.168.1.12:8080", "192.168.1.12"),
        ("http://[fd12::1]:3000", "fd12::1"),
    ],
)
async def test_local_kutt_redirect(resolver, origin, ip):
    resolve, lookup, sent, replies = resolver
    lookup.return_value = answers(ip)
    target = "http://inventory.lan:7745/location/abc?from=label"
    replies.append(httpx.Response(302, headers={"Location": target}))
    assert (await resolve(origin + "/lamp", origin)).json() == {"resolved_url": target}
    assert len(sent) == 1 and sent[0].url.host == ip
    assert sent[0].headers["host"] == origin.split("//")[1]


@pytest.mark.asyncio
async def test_each_intermediate_origin_requires_opt_in(resolver):
    resolve, lookup, sent, replies = resolver
    hop = httpx.Response(302, headers={"Location": "http://kutt:3000/lamp"})
    replies.append(hop)
    assert (await resolve()).status_code == 403
    assert lookup.await_count == len(sent) == 1
    target = "http://home.lan/a/123"
    lookup.side_effect = [answers(PUBLIC), answers("172.18.0.7")]
    replies.extend([hop, httpx.Response(302, headers={"Location": target})])
    assert (await resolve(trusted="https://short.test,http://kutt:3000")).json() == {"resolved_url": target}
    assert lookup.await_count == len(sent) == 3


@pytest.mark.asyncio
async def test_mixed_public_lan_dns_rejected(resolver):
    resolve, lookup, sent, _ = resolver
    lookup.return_value = answers(PUBLIC, "10.0.0.3")
    assert (await resolve()).status_code == 422
    assert not sent


def test_explicit_shortener_port_boundaries():
    settings = Settings(_env_file=None, qr_trusted_shorteners="http://kutt:1,https://kutt:65535,http://[fd00::1]:3000/")
    assert settings.qr_shortener_origins == {
        ("http", b"kutt", 1),
        ("https", b"kutt", 65535),
        ("http", b"fd00::1", 3000),
    }
