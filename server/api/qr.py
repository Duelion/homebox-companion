"""Resolve explicitly allowed short links. Homebox destinations are parsed without contacting them."""

import asyncio
import re
import socket
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from server.dependencies import require_auth

router = APIRouter(prefix="/qr", dependencies=[Depends(require_auth)])

RESOLVE_TIMEOUT_SECONDS = 5
MAX_REDIRECTS = 10
MAX_URL_LENGTH = 4096
LAN_NETWORKS = tuple(ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
HOMEBOX_PATH = re.compile(rb"/(?:location/[a-f0-9-]+|a/[^/?#]+)(?:/|[?]|$)", re.I)


class ResolveRequest(BaseModel):
    url: str


class ResolveResponse(BaseModel):
    resolved_url: str


def _public(address: IPv4Address | IPv6Address) -> bool:
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if isinstance(address, IPv6Address):
        # Do not allow scoped literals or transition mechanisms embedding IPv4.
        return not (address.scope_id or address.ipv4_mapped or address.sixtofour or address.teredo)
    # Azure's virtual platform address is globally numbered but host-local.
    return address != IPv4Address("168.63.129.16")


def _lan(address: IPv4Address | IPv6Address) -> bool:
    # AWS reserves this ULA range for instance-local services, including metadata.
    if isinstance(address, IPv6Address) and address in ip_network("fd00:ec2::/32"):
        return False
    return any(address.version == net.version and address in net for net in LAN_NETWORKS)


async def _addresses(host: str, port: int) -> list[str]:
    try:
        addresses = [ip_address(host)]
    except ValueError:
        answers = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(ip_address(str(answer[4][0])) for answer in answers))
    # A configured service may be local. Reject mixed public/private DNS,
    # loopback, metadata, link-local and other special-purpose networks.
    if not addresses or not (all(map(_public, addresses)) or all(map(_lan, addresses))):
        raise ValueError("Unsafe destination")
    return [str(address) for address in addresses]


def _parse(value: str, parent: httpx.URL | None = None) -> httpx.URL:
    if not value or len(value) > MAX_URL_LENGTH or "\\" in value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Invalid URL")
    url = parent.join(value) if parent else httpx.URL(value)
    if url.scheme not in {"http", "https"} or not url.raw_host or url.userinfo or b"%" in url.raw_host:
        raise ValueError("Invalid destination")
    return url


async def _headers(
    transport: httpx.AsyncBaseTransport, url: httpx.URL, address: str, method: str
) -> tuple[int, str | None]:
    # Connect only to the vetted numeric IP. Preserve the original HTTP authority
    # and TLS identity without allowing a second DNS lookup, cookies or proxies.
    request = httpx.Request(
        method,
        url.copy_with(host=address),
        headers={"Host": url.netloc.decode("ascii")},
        extensions={"sni_hostname": url.raw_host.decode("ascii")},
    )
    response = await transport.handle_async_request(request)
    try:
        locations = response.headers.get_list("location")
        if len(locations) > 1:
            raise ValueError("Ambiguous redirect")
        return response.status_code, locations[0] if locations else None
    finally:
        await response.aclose()


async def _resolve(
    url: httpx.URL, trusted: frozenset[tuple[str, bytes, int | None]], transport: httpx.AsyncBaseTransport
) -> str:
    previous: dict[tuple[str, bytes, int | None], set[str]] = {}
    for _ in range(MAX_REDIRECTS + 1):
        if HOMEBOX_PATH.search(url.raw_path.partition(b"?")[0]):
            return str(url)
        origin = (url.scheme, url.raw_host, url.port)
        if origin not in trusted:
            raise HTTPException(403, detail="Short link blocked. Add the trusted origin to HBC_QR_TRUSTED_SHORTENERS.")
        addresses = await _addresses(url.raw_host.decode("ascii"), url.port or (443 if url.scheme == "https" else 80))
        if origin in previous and set(addresses) != previous[origin]:
            raise ValueError("Shortener addresses changed during resolution")
        previous[origin] = set(addresses)
        for address in addresses:
            try:
                status, location = await _headers(transport, url, address, "HEAD")
            except httpx.ConnectError:
                continue
            if status == 405:
                status, location = await _headers(transport, url, address, "GET")
            break
        else:
            raise ValueError("No reachable destination")
        if status not in {301, 302, 303, 307, 308} or not location:
            raise ValueError("No Homebox destination")
        url = _parse(location, url)
    raise ValueError("Redirect limit")


@router.post("/resolve")
async def resolve_url(body: ResolveRequest, request: Request) -> ResolveResponse:
    """Follow a bounded chain of short links, validating every hop before connecting."""
    settings = request.app.state.settings
    try:
        async with asyncio.timeout(RESOLVE_TIMEOUT_SECONDS):
            # Do not reuse a TLS connection across different names sharing an IP.
            async with httpx.AsyncHTTPTransport(
                # Honor SSL_CERT_FILE / SSL_CERT_DIR for private CAs without
                # sending any request through environment-configured proxies.
                verify=httpx.create_ssl_context(trust_env=True),
                trust_env=False,
                limits=httpx.Limits(max_keepalive_connections=0),
            ) as transport:
                resolved = await _resolve(_parse(body.url.strip()), settings.qr_shortener_origins, transport)
                return ResolveResponse(resolved_url=resolved)
    except httpx.HTTPError, httpx.InvalidURL, ValueError, OSError:
        # Keep scanned URLs, redirect tokens and network errors out of logs and responses.
        raise HTTPException(422, detail="Could not resolve URL") from None
