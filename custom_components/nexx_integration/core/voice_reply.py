"""Short spoken replies for voice turns (Voice PE and other Assist satellites).

A voice turn's reply is read aloud, so length is latency: every extra
sentence is more text to generate and more speech to wait through. Text
turns (the app chat, HA's chat dialog) are unchanged.
"""

from __future__ import annotations

from typing import Any

VOICE_REPLY_PROMPT = (
    "VOICE REPLY: this reply will be spoken aloud by a speaker. Answer in one "
    "short sentence, two at most. Plain spoken words only: no lists, bullet "
    "points, markdown, emojis or symbols. Do not offer more help or ask whether "
    "they want details. When the answer is a list, name at most five items in "
    "one sentence and say how many more there are."
)


def is_voice_turn(user_input: Any) -> bool:
    """True when the turn comes from an Assist satellite (spoken, not typed)."""
    return bool(getattr(user_input, "satellite_id", None) or getattr(user_input, "device_id", None))


def voice_prompt(user_input: Any) -> str:
    """The voice-reply rule for a voice turn, "" otherwise."""
    return VOICE_REPLY_PROMPT if is_voice_turn(user_input) else ""
