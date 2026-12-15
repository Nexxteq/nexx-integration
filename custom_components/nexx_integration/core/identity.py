"""Request identity: one answer to "who is this?" for every entry point.

The user id scopes per-user data in the add-on (e.g. LLM memories) and the HA
token lets the add-on act as that user in the Nexx API (scenes, favourites).
Every entry point resolves an ``Identity`` here; everything downstream receives
the same three values (user id, HA token, HA context) however the user was
identified:

- app chat: the authenticated HA user and the request's own bearer token;
- HA conversation (Voice PE, HA Assist): the HA context user, else the voice
  speaker recognised by Assist Speaker ID (optional), else nobody. Their token
  is minted from the user's existing Nexxteq app login; nothing is created.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import time
from typing import Any

_LOGGER = logging.getLogger(__name__)

DEFAULT_USER = "default_user"
APP_CLIENT_ID = "https://app.nexxteq.com"


@dataclass(frozen=True)
class Identity:
    """Who a request is for, in the shape every downstream path expects."""

    user_id: str
    ha_token: str
    context: Any
    source: str  # "token" | "context" | "voice" | "none"


def resolve_request_user_id(hass_user: Any) -> str:
    """Return the authenticated HA user's id, or "default_user" if none."""
    return hass_user.id if hass_user else DEFAULT_USER


def identity_from_request(request: Any) -> Identity:
    """App chat: the authenticated HA user and the request's own bearer token."""
    user = request.get("hass_user")
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else ""
    return Identity(
        user_id=resolve_request_user_id(user),
        ha_token=token,
        context=request.get("hass_context"),
        source="token" if user else "none",
    )


def _last_use(token: Any) -> float:
    when = getattr(token, "last_used_at", None) or getattr(token, "created_at", None)
    return when.timestamp() if when else 0.0


async def mint_app_token(hass: Any, user_id: str) -> str:
    """A fresh access token from the user's existing Nexxteq app login, or "".

    Never creates users or logins: no app login (or any error) returns "".
    """
    try:
        user = await hass.auth.async_get_user(user_id)
        if user is None or not user.is_active:
            return ""
        now = time.time()
        logins = [
            t
            for t in user.refresh_tokens.values()
            if t.client_id == APP_CLIENT_ID
            and t.token_type == "normal"
            and not (t.expire_at and t.expire_at < now)
        ]
        if not logins:
            return ""
        newest = max(logins, key=_last_use)
        return hass.auth.async_create_access_token(newest)
    except Exception:  # noqa: BLE001 - identity must never break a turn
        _LOGGER.debug("Could not mint an app token for a user", exc_info=True)
        return ""


def _default_make_context(**kwargs: Any) -> Any:
    from homeassistant.core import Context

    return Context(**kwargs)


async def identity_for_conversation(
    hass: Any,
    user_input: Any,
    *,
    get_speaker: Any = None,
    make_context: Any = None,
) -> Identity:
    """HA conversation turn: HA context user, else voice speaker, else nobody.

    The returned context is for the LLM tool context only; HA's own conversation
    context is never replaced (its chat sessions refuse a user change with
    "Unauthorized").
    """
    try:
        from .speaker import current_speaker
    except ImportError:
        from speaker import current_speaker  # tests load modules by path

    original = getattr(user_input, "context", None)
    user_id = getattr(original, "user_id", None)
    source = "context"
    if not user_id:
        speaker = current_speaker(hass, get_speaker)
        user_id = speaker.user_id if speaker else None
        source = "voice"
    if not user_id:
        return Identity(DEFAULT_USER, "", original, "none")
    make = make_context or _default_make_context
    context = make(user_id=user_id, parent_id=getattr(original, "id", None))
    return Identity(user_id, await mint_app_token(hass, user_id), context, source)
