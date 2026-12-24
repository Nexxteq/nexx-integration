"""Customer onboarding wiring (card #55): store, app endpoints, admin actions.

Admin actions (HA admins only, response data shown in Developer tools → Actions):
- nexx_integration.create_invitation  -> {invitation_id, code, link, expires_at}
- nexx_integration.list_invitations   -> {invitations: [...]} (open ones)
- nexx_integration.revoke_invitation
Forgot password: /api/nexx/onboarding/recover + reset; the code email goes
HA -> Nexx API /api/email/recovery-code -> push relay -> email service.
Logic: core/onboarding.py. HA auth calls: core/onboarding_ha.py.
"""
from __future__ import annotations

import logging
from typing import Callable

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.storage import Store

from .const import DEFAULT_NEXX_API_URL, DOMAIN
from .core.notify import NotifyError, get_access_token, post_send
from .core.onboarding import (
    STORE_KEY,
    STORE_VERSION,
    FailureLimiter,
    InvitationBook,
    Onboarding,
    Recovery,
)
from .core.onboarding_ha import HaAuthOps
from .core.onboarding_views import (
    OnboardingCheckView,
    OnboardingRecoverView,
    OnboardingRegisterView,
    OnboardingResetView,
)

_LOGGER = logging.getLogger(__name__)

SERVICE_CREATE = "create_invitation"
SERVICE_LIST = "list_invitations"
SERVICE_REVOKE = "revoke_invitation"
RECOVERY_EMAIL_PATH = "/api/email/recovery-code"

CREATE_SCHEMA = vol.Schema(
    {
        vol.Optional("valid_days", default=7): vol.All(vol.Coerce(int), vol.Range(min=1, max=30)),
        vol.Optional("note", default=""): vol.All(cv.string, vol.Length(max=100)),
        vol.Optional("ha_url"): vol.All(cv.url, vol.Length(max=255)),
    }
)
REVOKE_SCHEMA = vol.Schema({vol.Required("invitation_id"): cv.string})


async def setup_onboarding(
    hass: HomeAssistant, entry: ConfigEntry, register_once: Callable[[object], None]
) -> None:
    domain_data = hass.data.setdefault(DOMAIN, {})
    # private=True: the file is readable by HA only (holds hashes + emails).
    book = InvitationBook(Store(hass, STORE_VERSION, STORE_KEY, private=True))
    await book.async_load()
    auth = HaAuthOps(hass)
    limiter = FailureLimiter()  # wrong codes of both kinds count together
    service = Onboarding(book, auth, limiter=limiter)
    domain_data["onboarding"] = service

    async def _deliver(email: str, code: str, language: str) -> None:
        nexx_api_url = domain_data.get("nexx_api_url", DEFAULT_NEXX_API_URL)
        try:
            await post_send(
                async_get_clientsession(hass),
                nexx_api_url,
                await get_access_token(hass),
                {"email": email, "code": code, "language": language},
                path=RECOVERY_EMAIL_PATH,
            )
        except NotifyError as err:  # HTTP status + Nexx API's answer; never the address or the code
            _LOGGER.warning("Password recovery: could not send the code email: %s", err)
        except Exception as err:
            _LOGGER.warning("Password recovery: could not send the code email: %s", type(err).__name__)

    async def _send_code(email: str, code: str, language: str) -> None:
        # In the background: the answer must not wait for (and so time) the email.
        hass.async_create_background_task(
            _deliver(email, code, language), "nexx_integration recovery email"
        )

    recovery = Recovery(book, auth, _send_code, limiter=limiter)
    domain_data["recovery"] = recovery
    for view in (OnboardingCheckView, OnboardingRegisterView, OnboardingRecoverView, OnboardingResetView):
        register_once(view(hass))

    async def _create(call: ServiceCall) -> dict:
        ha_url = call.data.get("ha_url")
        if not ha_url:
            try:
                ha_url = get_url(hass, allow_internal=False)
            except NoURLAvailableError as err:
                raise ServiceValidationError(
                    "This home has no external URL. Pass ha_url, or set it in "
                    "Settings → System → Network."
                ) from err
        return await service.create_invitation(
            valid_days=call.data["valid_days"],
            note=call.data["note"],
            created_by=call.context.user_id,
            ha_url=ha_url,
        )

    async def _list(call: ServiceCall) -> dict:
        return service.list_invitations()

    async def _revoke(call: ServiceCall) -> None:
        if not await service.revoke_invitation(call.data["invitation_id"]):
            raise ServiceValidationError("No invitation with that id.")

    async_register_admin_service(
        hass, DOMAIN, SERVICE_CREATE, _create, CREATE_SCHEMA, SupportsResponse.ONLY
    )
    async_register_admin_service(hass, DOMAIN, SERVICE_LIST, _list, vol.Schema({}), SupportsResponse.ONLY)
    async_register_admin_service(hass, DOMAIN, SERVICE_REVOKE, _revoke, REVOKE_SCHEMA)

    def _unload() -> None:
        for name in (SERVICE_CREATE, SERVICE_LIST, SERVICE_REVOKE):
            hass.services.async_remove(DOMAIN, name)
        if domain_data.get("onboarding") is service:
            domain_data.pop("onboarding")
        if domain_data.get("recovery") is recovery:
            domain_data.pop("recovery")

    entry.async_on_unload(_unload)
