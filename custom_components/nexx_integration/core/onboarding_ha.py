"""HA auth calls for onboarding (card #55): create / remove a customer user, reset a password.

There is no public HA API that lets a non-admin create a user, so this uses
the same internal calls as HA's own Users screen (websocket handlers
``config/auth/create`` + ``config/auth_provider/homeassistant/create``).
They are kept in this one class and tested against real Home Assistant in
``tests/test_onboarding_real_ha.py``: if a release changes them, that test fails.
"""
from __future__ import annotations

from typing import Any

from .onboarding import OnboardingError

GROUP_ID_USER = "system-users"  # homeassistant.auth.const.GROUP_ID_USER (non-admin)


class HaAuthOps:
    def __init__(self, hass: Any) -> None:
        self._hass = hass

    def _provider(self) -> Any:
        from homeassistant.auth.providers import homeassistant as auth_ha

        return auth_ha.async_get_provider(self._hass)

    async def existing_user_ids(self) -> set[str]:
        return {user.id for user in await self._hass.auth.async_get_users()}

    async def create_user(self, *, name: str, username: str, password: str) -> str:
        """Non-admin user with username/password login. Returns the user id."""
        from homeassistant.auth.providers.homeassistant import InvalidUser

        # HA makes the first non-system user the owner (admin). A box without
        # an owner has not finished HA's own setup: never hand that to a customer.
        if not any(not u.system_generated for u in await self._hass.auth.async_get_users()):
            raise OnboardingError("not_ready", "This home is not set up yet. Ask your installer.", 503)
        provider = self._provider()
        # First, so a taken username fails before anything exists (HA checks it).
        try:
            await provider.async_add_auth(username, password)
        except InvalidUser as err:
            raise OnboardingError("username_taken", "This username is already taken.", 409) from err
        user = None
        try:
            user = await self._hass.auth.async_create_user(name, group_ids=[GROUP_ID_USER])
            credentials = await provider.async_get_or_create_credentials({"username": username})
            await self._hass.auth.async_link_user(user, credentials)
            if user.is_admin:  # never hand out an admin account
                raise RuntimeError("onboarding created an admin user")
        except BaseException:
            await self.remove_user(user.id if user else None, username)
            raise
        return user.id

    async def remove_user(self, user_id: str | None, username: str) -> None:
        """Undo create_user (best effort, each part on its own)."""
        from homeassistant.auth.providers.homeassistant import InvalidUser

        if user_id and (user := await self._hass.auth.async_get_user(user_id)):
            await self._hass.auth.async_remove_user(user)  # also drops linked credentials + auth
        try:
            await self._provider().async_remove_auth(username)
        except InvalidUser:
            pass  # already gone with the user

    async def set_password(self, user_id: str, password: str) -> str:
        """New password for the user's username login (forgot password). Returns the username."""
        user = await self._hass.auth.async_get_user(user_id)
        username = next(
            (c.data.get("username") for c in (user.credentials if user else [])
             if c.auth_provider_type == "homeassistant"),
            None,
        )
        if not username:  # no username login: nothing to recover
            raise OnboardingError("invalid_code", "This code is not valid.")
        await self._provider().async_change_password(username, password)
        return username

    async def revoke_sessions(self, user_id: str) -> None:
        """Sign the user out everywhere (every refresh token, so every app/browser)."""
        user = await self._hass.auth.async_get_user(user_id)
        for token in list(user.refresh_tokens.values()) if user else []:
            self._hass.auth.async_remove_refresh_token(token)

    async def add_person(self, name: str, user_id: str) -> None:
        if "person" not in self._hass.config.components:
            return
        from homeassistant.components.person import async_create_person

        await async_create_person(self._hass, name, user_id=user_id)
