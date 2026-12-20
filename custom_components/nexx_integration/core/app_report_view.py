"""POST /api/hga/bug_report: the app reports a failed call to the integration or an add-on.

Each accepted report becomes one ERROR record of logger APP_LOGGER. The Nexx Bug Reporter add-on
reads that record from the HA core log and sends it, cleaned, as component ``nexx_app``.
Only fixed-shape fields are accepted (no free text, no query strings), so nothing personal can
reach the log through this endpoint.
"""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from typing import Any, Callable

from aiohttp import web

from homeassistant.components.http import HomeAssistantView

APP_LOGGER = "custom_components.nexx_integration.app_report"
_LOG = logging.getLogger(APP_LOGGER)

MAX_REPORTS = 30   # per WINDOW_S, for the whole box: a broken app cannot flood the log
WINDOW_S = 600

_FIELDS = {"error_type", "method", "route", "status", "app_version"}
_ERROR_TYPE = re.compile(r"[A-Za-z][A-Za-z0-9_.]{0,79}")
# The app sends route templates (`/api/nexx_api/rooms/{id}`), not concrete ids.
_ROUTE = re.compile(r"/[A-Za-z0-9_./{}-]{0,119}")
_VERSION = re.compile(r"\d[0-9A-Za-z.+_-]{0,39}")
_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "WS"}


def format_report(body: Any) -> str | None:
    """The log message for a valid report, or None when anything is off."""
    if not isinstance(body, dict) or not set(body) <= _FIELDS:
        return None
    error_type, route, version = body.get("error_type"), body.get("route"), body.get("app_version")
    method, status = body.get("method"), body.get("status")
    if not all(isinstance(v, str) for v in (error_type, route, version)):
        return None
    if not (_ERROR_TYPE.fullmatch(error_type) and _ROUTE.fullmatch(route) and _VERSION.fullmatch(version)):
        return None
    if method is not None and method not in _METHODS:
        return None
    if status is not None and (type(status) is not int or not 100 <= status <= 599):
        return None
    where = f"{method} {route}" if method else route
    http = f" (HTTP {status})" if status is not None else ""
    return f"App error {error_type} on {where}{http}, app {version}"


class HGAAppReportView(HomeAssistantView):
    """Any logged-in user's app may report; the user is not logged."""

    url = "/api/hga/bug_report"
    name = "api:hga:bug_report"
    requires_auth = True

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._recent: deque[float] = deque()

    async def post(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"error": "invalid_json"}, status=400)
        message = format_report(body)
        if message is None:
            return web.json_response({"error": "invalid_report"}, status=400)
        now = self._clock()
        while self._recent and self._recent[0] <= now - WINDOW_S:
            self._recent.popleft()
        if len(self._recent) >= MAX_REPORTS:
            return web.json_response({"error": "too_many_reports"}, status=429)
        self._recent.append(now)
        _LOG.error("%s", message)
        return web.Response(status=204)
