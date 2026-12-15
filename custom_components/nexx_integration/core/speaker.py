"""Optional voice speaker identity from Assist Speaker ID.

Assist Speaker ID (custom component ``speaker_id``) recognises who is talking
in a voice pipeline run. ``core/identity.py`` uses the recognised speaker's
Home Assistant user as the turn's identity. No name is added to the prompt.
When Speaker ID is not installed, did not recognise anyone, or fails in any
way, ``current_speaker`` returns None and nothing changes.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any, Callable

_LOGGER = logging.getLogger(__name__)

@dataclass(frozen=True)
class Speaker:
    """A recognised speaker: their HA user id (if linked) and display name."""

    user_id: str | None
    name: str | None


def _load_get_speaker() -> Callable[..., Any] | None:
    try:
        from custom_components.speaker_id.api import get_speaker
    except Exception:  # not installed, or an incompatible version
        return None
    return get_speaker


def current_speaker(hass: Any, get_speaker: Callable[..., Any] | None = None) -> Speaker | None:
    """Return the speaker of the current voice utterance, or None.

    None when Speaker ID is not installed, the request is not from a voice
    pipeline run, nobody was recognised with confidence, or anything fails.
    """
    if get_speaker is None:
        get_speaker = _load_get_speaker()
    if get_speaker is None:
        return None
    try:
        result = get_speaker(hass)
    except Exception:  # noqa: BLE001 - optional integration must never break a turn
        _LOGGER.debug("Speaker ID lookup failed", exc_info=True)
        return None
    if result is None or not getattr(result, "speaker", None):
        return None
    user_id = getattr(result, "user_id", None) or None
    name = getattr(result, "name", None) or getattr(result, "speaker", None) or None
    return Speaker(user_id=user_id, name=name)


def extra_prompt(extra_system_prompt: str | None) -> str:
    """HA's extra_system_prompt for this turn, forwarded as is ("" for none)."""
    return (extra_system_prompt or "").strip()
