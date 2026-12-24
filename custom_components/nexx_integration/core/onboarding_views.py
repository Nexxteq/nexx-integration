"""Unauthenticated onboarding endpoints the app calls before an account exists (card #55).

POST /api/nexx/onboarding/check     {code}                                  -> 200
POST /api/nexx/onboarding/register  {code, name, email, username, password} -> 201
POST /api/nexx/onboarding/recover   {email, language?}                      -> 202 {sent}
POST /api/nexx/onboarding/reset     {email, code, password}                 -> 200 {username}
Errors: {"error": text, "code": stable code}. Contract: the card's feature plan.

Registered once per process (HA never removes views), so they read the live
Onboarding service from hass.data on every request; none while unloaded -> 503.
"""
from __future__ import annotations

import logging
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView

from .onboarding import OnboardingError

_LOGGER = logging.getLogger(__name__)
DOMAIN = "nexx_integration"


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


class _OnboardingView(HomeAssistantView):
    requires_auth = False  # the caller has no account yet; codes + limiter protect it
    _service = "onboarding"  # key in hass.data[DOMAIN]
    _action = ""
    _ok_status = 200

    def __init__(self, hass: Any) -> None:
        self._hass = hass

    async def post(self, request: web.Request) -> web.Response:
        service = self._hass.data.get(DOMAIN, {}).get(self._service)
        if service is None:
            return _error(503, "not_ready", "Onboarding is not available right now.")
        try:
            body = await request.json()
        except ValueError:
            return _error(400, "invalid_request", "Expected a JSON body.")
        try:
            result = await getattr(service, self._action)(body)
        except OnboardingError as err:
            return _error(err.status, err.code, err.message)
        except Exception:  # never leak internals to an unauthenticated caller
            _LOGGER.exception("Onboarding %s failed", self._action)
            return _error(500, "internal_error", "Something went wrong. Try again later.")
        return web.json_response(result, status=self._ok_status)


class OnboardingCheckView(_OnboardingView):
    url = "/api/nexx/onboarding/check"
    name = "api:nexx:onboarding:check"
    _action = "check"


class OnboardingRegisterView(_OnboardingView):
    url = "/api/nexx/onboarding/register"
    name = "api:nexx:onboarding:register"
    _action = "register"
    _ok_status = 201


class OnboardingRecoverView(_OnboardingView):
    url = "/api/nexx/onboarding/recover"
    name = "api:nexx:onboarding:recover"
    _service = "recovery"
    _action = "recover"
    _ok_status = 202


class OnboardingResetView(_OnboardingView):
    url = "/api/nexx/onboarding/reset"
    name = "api:nexx:onboarding:reset"
    _service = "recovery"
    _action = "reset"
