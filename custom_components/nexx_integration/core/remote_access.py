"""Nexx Remote Access: the app's consent calls, forwarded to the add-on (card #37).

``/api/nexx_remote_access/<path>`` (HA auth, any logged-in user) forwards exactly four calls to
the Nexx Remote Access add-on on the internal network:

    GET  requests                    pending requests, active session, approver names
    POST requests/{id}/accept|deny   the approver's answer
    POST revoke                      end the active session now

The caller's HA user id is added by this view (never taken from the request): ``ha_user_id`` in the
POST body, header ``X-Nexx-HA-User-Id`` on GET, with the shared secret the add-on announced through
Supervisor discovery (service ``nexx_integration``, ``kind: remote_access``). Who may answer is the
add-on's choice (card #91: its ``approvers`` option, HA admins by default, never the installer), so
non-admins are let through. An add-on older than that doesn't check GET callers (no ``approvers`` in
its answer): then a non-admin gets ``403 not_admin`` here, as before.
No secrets or house data here: this repo is public.
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

DISCOVERY_KIND = "remote_access"
DATA_KEY = "remote_access"
SECRET_HEADER = "X-Nexx-Remote-Secret"
USER_HEADER = "X-Nexx-HA-User-Id"
_HOST = re.compile(r"[A-Za-z0-9-]{1,63}")  # a Supervisor DNS name, never a URL
_SLUG = re.compile(r"(?:[a-z0-9]{1,40}_)?nexx_remote_access")
_ROUTES = (
    ("GET", re.compile(r"requests")),
    ("POST", re.compile(r"requests/req_[A-Za-z0-9_-]{1,100}/(accept|deny)")),
    ("POST", re.compile(r"revoke")),
)
_TIMEOUT = aiohttp.ClientTimeout(total=150)  # accept waits for the tunnel (up to ~100 s)


def parse_discovery(config: dict[str, Any]) -> dict[str, Any] | None:
    """Return {host, port, secret} from a remote-access discovery message, else None."""
    if not isinstance(config, dict) or config.get("kind") != DISCOVERY_KIND:
        return None
    host, port, secret = config.get("host"), config.get("port"), config.get("secret")
    if not (isinstance(host, str) and _HOST.fullmatch(host)):
        return None
    if not (isinstance(port, int) and 0 < port < 65536):
        return None
    if not (isinstance(secret, str) and len(secret) >= 32):
        return None
    return {"host": host, "port": port, "secret": secret}


def store_discovery(hass: HomeAssistant, config: dict[str, Any], slug: str | None) -> bool:
    """Keep the add-on's address in memory (Supervisor re-sends discovery on every HA start).

    Only the Nexx Remote Access add-on (slug ``nexx_remote_access`` or ``<repo>_nexx_remote_access``)
    is accepted, and once one add-on is known another slug never replaces it: a different add-on
    must not redirect the app's consent calls. The same add-on may update itself (new secret).
    """
    if not (isinstance(slug, str) and _SLUG.fullmatch(slug)):
        return False
    parsed = parse_discovery(config)
    if parsed is None:
        return False
    data = hass.data.setdefault(DOMAIN, {})
    known = data.get(DATA_KEY)
    if known and known.get("slug") != slug:
        _LOGGER.warning("Ignored remote access discovery from another add-on (%s)", slug)
        return False
    data[DATA_KEY] = {**parsed, "slug": slug}
    _LOGGER.info("Nexx Remote Access add-on discovered at %s:%s", parsed["host"], parsed["port"])
    return True


def route(method: str, path: str) -> str | None:
    """Map an allowed (method, path) to the add-on path, else None."""
    for m, pattern in _ROUTES:
        if m == method and pattern.fullmatch(path):
            return f"/api/{path}"
    return None


def _checks_callers(data: bytes) -> bool:
    """True if the add-on's GET answer comes from a version that checks who asks (card #91)."""
    try:
        parsed = json.loads(data)
    except ValueError:
        return False
    return isinstance(parsed, dict) and isinstance(parsed.get("approvers"), list)


class RemoteAccessView(HomeAssistantView):
    """Forwarder to the Nexx Remote Access add-on (the add-on decides who may answer)."""

    url = "/api/nexx_remote_access/{path:.*}"
    name = "api:nexx_remote_access"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    async def _forward(self, request: web.Request, path: str) -> web.Response:
        user = request.get("hass_user")
        if not (user and getattr(user, "id", None)):
            return web.json_response({"error": "not_admin"}, status=403)
        is_admin = bool(getattr(user, "is_admin", False))
        upstream_path = route(request.method, path)
        if upstream_path is None:
            return web.json_response({"error": "not_found"}, status=404)
        cfg = (getattr(self._hass, "data", None) or {}).get(DOMAIN, {}).get(DATA_KEY)
        if not cfg:
            return web.json_response({"error": "remote_access_not_installed"}, status=503)
        session = async_get_clientsession(self._hass)
        url = f"http://{cfg['host']}:{cfg['port']}{upstream_path}"
        body = {"ha_user_id": user.id} if request.method == "POST" else None
        headers = {SECRET_HEADER: cfg["secret"]}
        if request.method == "GET":
            headers[USER_HEADER] = user.id
        try:
            async with session.request(
                request.method, url, json=body, headers=headers, timeout=_TIMEOUT
            ) as resp:
                data = await resp.read()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError):
            _LOGGER.warning("Nexx Remote Access add-on unreachable")
            return web.json_response({"error": "remote_access_unreachable"}, status=502)
        if status == 204 or not data:
            return web.Response(status=status)
        if request.method == "GET" and status == 200 and not is_admin and not _checks_callers(data):
            return web.json_response({"error": "not_admin"}, status=403)
        return web.Response(status=status, body=data, content_type="application/json")

    async def get(self, request: web.Request, path: str) -> web.Response:
        return await self._forward(request, path)

    async def post(self, request: web.Request, path: str) -> web.Response:
        return await self._forward(request, path)
