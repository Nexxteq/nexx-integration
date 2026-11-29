"""Request identity helpers.

The user id scopes per-user data in the add-on (e.g. LLM memories), so it
must come from HA's authenticated request, never from the request body.
"""

from __future__ import annotations

from typing import Any


def resolve_request_user_id(hass_user: Any) -> str:
    """Return the authenticated HA user's id, or "default_user" if none."""
    return hass_user.id if hass_user else "default_user"
