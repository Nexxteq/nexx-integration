"""Optional voice speaker identity from Assist Speaker ID.

Assist Speaker ID (custom component ``speaker_id``) recognises who is talking
in a voice pipeline run. When it is installed and recognised someone, Nexx uses
that person's Home Assistant user to scope per-user data (e.g. LLM memories) and
tells the model who is speaking. When it is not installed, did not recognise
anyone, or fails in any way, nothing changes: every function here degrades to
"no speaker".

Requests keep running with their own Home Assistant context. Only the user id
sent to the add-on changes; switching the HA context user is refused by Home
Assistant's chat sessions ("Unauthorized").
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any, Callable

_LOGGER = logging.getLogger(__name__)

SPEAKER_LINE = "The person speaking is {name}."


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


def resolve_user_id(context_user_id: str | None, speaker: Speaker | None) -> str:
    """The user id for the add-on: the HA context user, else the speaker's, else default."""
    if context_user_id:
        return context_user_id
    if speaker and speaker.user_id:
        return speaker.user_id
    return "default_user"


def extra_prompt(extra_system_prompt: str | None, speaker: Speaker | None) -> str:
    """Text to append to the system prompt for this turn ("" for none).

    HA's ``extra_system_prompt`` is forwarded as is (Speaker ID's own agent puts
    the speaker line there). Without it, a recognised speaker's name is added.
    """
    extra = (extra_system_prompt or "").strip()
    if extra:
        return extra
    if speaker and speaker.name:
        return SPEAKER_LINE.format(name=speaker.name)
    return ""
