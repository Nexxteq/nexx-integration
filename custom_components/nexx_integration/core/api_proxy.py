"""Authenticated reverse proxy to the Nexx API add-on.

The mobile app reaches the Nexx API add-on ONLY through this view, over the
single HA URL (whatever exposure the user has), so the API port is never
public and no `-api` subdomain is needed. Every request is authenticated by HA
(``requires_auth = True``) and the caller's HA Bearer is forwarded verbatim to
the add-on, which treats the API as its single source of truth.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import aiohttp
from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# Hop-by-hop headers (RFC 7230 6.1) plus Host/Content-Length: these describe a
# single transport connection and must never be forwarded end-to-end. Host is
# stripped so the fixed upstream host is used; Content-Length is dropped because
# the body is re-streamed (aiohttp recomputes framing).
_HOP_BY_HOP: frozenset[str] = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)

# Upstream RESPONSE headers that must be dropped on top of the hop-by-hop set:
# aiohttp auto-decompresses the body, so re-advertising the original encoding or
# length would misframe the already-decoded bytes we stream back.
_DROP_RESPONSE_HEADERS: frozenset[str] = _HOP_BY_HOP | {
    "content-encoding",
    "content-length",
}

_CHUNK = 65536
_TIMEOUT_S = 300


class NexxApiProxyView(HomeAssistantView):
    """Catch-all authenticated proxy: ``/api/nexx_api/<path>`` -> API add-on."""

    url = "/api/nexx_api/{path:.*}"
    name = "api:nexx_api_proxy"
    requires_auth = True

    def __init__(self, hass: HomeAssistant, nexx_api_url: str) -> None:
        """Store hass and a seed upstream base URL.

        The view is registered once per HA process, but a reload may change the
        configured Nexx API URL. So the live value in ``hass.data[DOMAIN]`` is
        preferred at request time; the constructor arg is only the seed/fallback
        used before setup has populated it (and in unit tests). Either way the
        base URL is fixed from config — only the captured path is appended, so
        the scheme/host can never be influenced by the request.
        """
        self._hass = hass
        self._seed_base = nexx_api_url.rstrip("/")

    @property
    def _base(self) -> str:
        """Current upstream base URL, preferring the live reloaded value."""
        data = getattr(self._hass, "data", None) or {}
        url = data.get(DOMAIN, {}).get("nexx_api_url")
        return url.rstrip("/") if url else self._seed_base

    def _build_upstream_call(
        self, request: web.Request
    ) -> tuple[str, str, dict[str, str], str | None]:
        """Pure mapping: (method, url, forwarded headers, query string).

        The URL is ``{base}/{captured path}`` — the captured path is appended as
        a plain path segment, never interpreted as a full URL, so it cannot
        redirect the request to another host.
        """
        path = request.match_info.get("path", "")
        url = f"{self._base}/{path}"
        headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower() not in _HOP_BY_HOP
        }
        params = request.query_string or None
        return request.method, url, headers, params

    async def _proxy(self, request: web.Request) -> web.StreamResponse:
        """Stream the request to the add-on and the response back."""
        method, url, headers, params = self._build_upstream_call(request)
        session = async_get_clientsession(self._hass)
        # Only forward a streamed body when the request actually has one;
        # otherwise aiohttp would send a pointless chunked empty body.
        body = request.content.iter_chunked(_CHUNK) if request.body_exists else None
        try:
            upstream = await session.request(
                method,
                url,
                headers=headers,
                params=params,
                data=body,
                timeout=aiohttp.ClientTimeout(total=_TIMEOUT_S),
                allow_redirects=False,
                # Never synthesize a Content-Type. aiohttp injects
                # application/octet-stream for a streamed body with no
                # Content-Type; bodyless app requests (e.g. scene trigger) send
                # none and Fastify then rejects octet-stream with 415. The
                # forwarded Content-Type must be EXACTLY what the client sent.
                skip_auto_headers=["Content-Type"],
            )
        except (aiohttp.ClientError, TimeoutError):
            # No request text and no internal URL in the response body.
            _LOGGER.warning("Nexx API proxy: upstream unreachable")
            return web.json_response({"error": "Nexx API unreachable"}, status=502)

        # Forward every upstream response header except hop-by-hop ones and the
        # framing headers aiohttp already recomputed for the decoded body.
        resp_headers = {
            name: value
            for name, value in upstream.headers.items()
            if name.lower() not in _DROP_RESPONSE_HEADERS
        }
        response = web.StreamResponse(status=upstream.status, headers=resp_headers)
        await response.prepare(request)
        disconnected = False
        try:
            async for chunk in upstream.content.iter_chunked(_CHUNK):
                await response.write(chunk)
        except (ConnectionResetError, asyncio.CancelledError):
            # Client went away mid-stream: close (don't drain) the upstream so
            # we don't pull the rest of a large aborted response into the pool.
            disconnected = True
            upstream.close()
            raise
        finally:
            if not disconnected:
                upstream.release()
        await response.write_eof()
        return response

    async def get(self, request: web.Request, path: str) -> web.StreamResponse:
        """Proxy a GET."""
        return await self._proxy(request)

    async def post(self, request: web.Request, path: str) -> web.StreamResponse:
        """Proxy a POST."""
        return await self._proxy(request)

    async def put(self, request: web.Request, path: str) -> web.StreamResponse:
        """Proxy a PUT."""
        return await self._proxy(request)

    async def delete(self, request: web.Request, path: str) -> web.StreamResponse:
        """Proxy a DELETE."""
        return await self._proxy(request)

    async def patch(self, request: web.Request, path: str) -> web.StreamResponse:
        """Proxy a PATCH."""
        return await self._proxy(request)

    async def head(self, request: web.Request, path: str) -> web.StreamResponse:
        """Proxy a HEAD (let the upstream decide if it supports it)."""
        return await self._proxy(request)

    # NB: no `options` handler. HA's HTTP CORS layer installs the OPTIONS
    # *preflight* handler on this resource itself (see homeassistant
    # components/http/cors.py `_allow_cors`). Defining our own `options` route
    # makes HA register it on the resource first, and aiohttp_cors then raises
    # "already has OPTIONS handler" when it adds the preflight — crashing
    # async_setup_entry on the first registration. The mobile app never sends a
    # CORS preflight (it is not a browser), so forwarding OPTIONS upstream buys
    # nothing; browser clients get HA's standard CORS preflight response.
