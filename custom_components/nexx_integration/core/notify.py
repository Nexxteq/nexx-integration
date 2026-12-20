"""Push notifications: the send_notification action's logic.

HA automation -> nexx_integration.send_notification -> Nexx API
POST /api/notifications/send -> vendor push relay -> Firebase -> phone.

The Nexx API accepts the call only from an HA admin. The integration has no
user of its own, so it uses a hidden HA system user ("Nexx Integration", admin
group) and sends a short-lived access token of that user. No HA imports at
module level: tests load this file without Home Assistant installed.
"""
from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

SYSTEM_USER_NAME = "Nexx Integration"
ADMIN_GROUP_ID = "system-admin"  # homeassistant.auth.const.GROUP_ID_ADMIN
SEND_PATH = "/api/notifications/send"

# Serialises get-or-create so two first calls can't each create the user/token.
_LOCK = asyncio.Lock()


class NotifyError(Exception):
    """The notification could not be handed to the Nexx API."""


def build_send_body(data: dict[str, Any]) -> dict[str, Any]:
    """Map the action's fields to the Nexx API request body."""
    body: dict[str, Any] = {
        "title": data["title"],
        "body": data["message"],
        "critical": bool(data.get("critical", False)),
    }
    user_ids = [u for u in (data.get("user_ids") or []) if u]
    if user_ids:
        body["userIds"] = user_ids
    extra = data.get("data") or {}
    if extra:
        body["data"] = {str(k): str(v) for k, v in extra.items()}
    return body


async def post_send(
    session: Any,
    nexx_api_url: str,
    access_token: str,
    body: dict[str, Any],
    timeout: float = 15,
    path: str = SEND_PATH,
) -> None:
    """POST to the Nexx API (default: a notification). Raises NotifyError on any failure."""
    url = f"{nexx_api_url.rstrip('/')}{path}"
    try:
        async with session.post(
            url,
            json=body,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            if resp.status >= 400:
                detail = (await resp.text())[:200]
                raise NotifyError(f"Nexx API refused the notification (HTTP {resp.status}): {detail}")
    except aiohttp.ClientError as err:
        raise NotifyError(f"Could not reach the Nexx API: {err}") from err
    except asyncio.TimeoutError as err:
        raise NotifyError("The Nexx API did not answer in time") from err


async def get_access_token(hass: Any) -> str:
    """Short-lived access token of the hidden "Nexx Integration" admin system user."""
    async with _LOCK:
        user = next(
            (
                u
                for u in await hass.auth.async_get_users()
                if u.system_generated and u.name == SYSTEM_USER_NAME
            ),
            None,
        )
        if user is None:
            user = await hass.auth.async_create_system_user(SYSTEM_USER_NAME, group_ids=[ADMIN_GROUP_ID])
        refresh_token = next(iter(user.refresh_tokens.values()), None)
        if refresh_token is None:
            refresh_token = await hass.auth.async_create_refresh_token(user)
        return hass.auth.async_create_access_token(refresh_token)
