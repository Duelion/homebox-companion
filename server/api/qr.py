"""Resolve public short links without requesting private Homebox destinations."""

import asyncio
import socket
from ipaddress import IPv4Address, IPv6Address, ip_address

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from server.dependencies import require_auth

router = APIRouter(prefix="/qr", dependencies=[Depends(require_auth)])

RESOLVE_TIMEOUT_SECONDS = 5
MAX_REDIRECTS = 10
MAX_URL_LENGTH = 4096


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


async def _addresses(host: str, port: int) -> list[str]:
    try:
        addresses = [ip_address(host)]
    except ValueError:
        answers = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(ip_address(str(answer[4][0])) for answer in answers))
    if not addresses or not all(_public(address) for address in addresses):
        raise ValueError("Non-public destination")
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


async def _resolve(url: httpx.URL, homebox_hosts: set[bytes], transport: httpx.AsyncBaseTransport) -> str:
    for _ in range(MAX_REDIRECTS + 1):
        if url.raw_host in homebox_hosts:
            # The scanner only needs the URL to extract the location or asset ID.
            return str(url)
        if url.port is not None:
            # HTTPX normalizes the scheme's default port to None.
            raise ValueError("Nonstandard port")
        addresses = await _addresses(url.raw_host.decode("ascii"), 443 if url.scheme == "https" else 80)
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
            return str(url)
        url = _parse(location, url)
    raise ValueError("Redirect limit")


@router.post("/resolve")
async def resolve_url(body: ResolveRequest, request: Request) -> ResolveResponse:
    """Follow a bounded chain of short links, validating every hop before connecting."""
    settings = request.app.state.settings
    try:
        hosts = {httpx.URL(base).raw_host for base in (settings.homebox_url, settings.effective_link_base_url)}
        async with asyncio.timeout(RESOLVE_TIMEOUT_SECONDS):
            # Do not reuse a TLS connection across different names sharing an IP.
            async with httpx.AsyncHTTPTransport(
                trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)
            ) as transport:
                resolved = await _resolve(_parse(body.url.strip()), hosts, transport)
                return ResolveResponse(resolved_url=resolved)
    except httpx.HTTPError, httpx.InvalidURL, ValueError, OSError:
        # Keep scanned URLs, redirect tokens and network errors out of logs and responses.
        raise HTTPException(422, detail="Could not resolve URL") from None
