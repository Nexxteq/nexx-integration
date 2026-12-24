"""Multi-turn voice helpers (no Home Assistant imports, so tests load it by path).

HA keeps a chat log per conversation_id for 5 minutes and a voice satellite
reuses that id for its follow-up. These helpers turn the log into the
``messages`` history the add-on takes, and decide whether the satellite should
reopen the mic after the reply.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

# Most recent turns sent to the add-on. A voice exchange is a few turns; the
# cap only stops a long chat from growing the prompt (and its cost).
MAX_HISTORY_MESSAGES = 20

# Same endings as HA's ChatLog.continue_conversation: "?", the Greek question
# mark (";") and the full-width one ("？").
_QUESTION_ENDINGS = ("?", ";", "？")


def history_messages(
    contents: Iterable[Any], max_messages: int = MAX_HISTORY_MESSAGES
) -> list[dict[str, str]]:
    """User and assistant text turns from a chat log, oldest first.

    Skips system prompts, tool results and empty (tool-call-only) turns. Keeps
    the last ``max_messages`` and never starts on an assistant turn.
    """
    messages = [
        {"role": c.role, "content": c.content}
        for c in contents
        if getattr(c, "role", None) in ("user", "assistant")
        and isinstance(getattr(c, "content", None), str)
        and c.content.strip()
    ]
    messages = messages[-max_messages:]
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    return messages


def asks_follow_up(reply: str | None) -> bool:
    """True when the reply ends with a question, so the mic should reopen."""
    return bool(reply) and reply.strip().endswith(_QUESTION_ENDINGS)
