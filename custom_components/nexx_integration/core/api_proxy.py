"""Authenticated reverse proxy to the Nexx API add-on.

The mobile app reaches the Nexx API add-on ONLY through this view, over the
single HA URL (whatever exposure the user has), so the API port is never
public and no `-api` subdomain is needed. Every request is authenticated by HA
(``requires_auth = True``) and the caller's HA Bearer is forwarded verbatim to
the add-on, which treats the API as its single source of truth.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import aiohttp
from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers.aiohttp_client import async_get_clientsession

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

_CHUNK = 65536
_TIMEOUT_S = 300


class NexxApiProxyView(HomeAssistantView):
    """Catch-all authenticated proxy: ``/api/nexx_api/<path>`` -> API add-on."""

    url = "/api/nexx_api/{path:.*}"
    name = "api:nexx_api_proxy"
    requires_auth = True

    def __init__(self, hass: HomeAssistant, nexx_api_url: str) -> None:
        """Store hass and the FIXED upstream base URL."""
        self._hass = hass
        # The base URL is fixed from config; only the captured path is ever
        # appended. The scheme/host can never be influenced by the request.
        self._base = nexx_api_url.rstrip("/")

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
        try:
            upstream = await session.request(
                method,
                url,
                headers=headers,
                params=params,
                data=request.content.iter_chunked(_CHUNK),
                timeout=aiohttp.ClientTimeout(total=_TIMEOUT_S),
                allow_redirects=False,
            )
        except (aiohttp.ClientError, TimeoutError):
            # No request text and no internal URL in the response body.
            _LOGGER.warning("Nexx API proxy: upstream unreachable")
            return web.json_response({"error": "Nexx API unreachable"}, status=502)

        resp_headers = {}
        content_type = upstream.headers.get("Content-Type")
        if content_type:
            resp_headers["Content-Type"] = content_type
        response = web.StreamResponse(status=upstream.status, headers=resp_headers)
        await response.prepare(request)
        try:
            async for chunk in upstream.content.iter_chunked(_CHUNK):
                await response.write(chunk)
        finally:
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
