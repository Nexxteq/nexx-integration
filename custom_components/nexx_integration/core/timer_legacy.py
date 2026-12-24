"""Old pool timers (``timer.hga_1..5`` + an ``[HGA Timer…`` automation each).

Kept for one release so boxes with timers from an older add-on still clean up.
Pure, no HA imports.
"""
from __future__ import annotations

import re
from typing import Any, Callable

PREFIX = "[HGA Timer"
_ALIAS_RE = re.compile(r"^\[HGA Timer:(timer\.[a-z0-9_]+)\]")
_DESC_RE = re.compile(r"Timer: (timer\.[a-z0-9_]+)")
_POOL_RE = re.compile(r"^timer\.hga_[1-9][0-9]?$")


def is_pool_helper(entity_id: Any) -> bool:
    return isinstance(entity_id, str) and bool(_POOL_RE.match(entity_id))


def timer_of(automation: dict[str, Any]) -> str | None:
    """The timer an old timer automation belongs to (alias first, then description)."""
    alias = automation.get("alias") or ""
    if not alias.startswith(PREFIX):
        return None
    match = _ALIAS_RE.match(alias) or _DESC_RE.search(automation.get("description") or "")
    return match.group(1) if match else None


def orphans(
    automations: list[dict[str, Any]], state_of: Callable[[str], str | None]
) -> list[dict[str, Any]]:
    """Timer automations whose timer is idle or gone. Paused is not an orphan."""
    found = []
    for automation in automations:
        timer = timer_of(automation)
        if timer is None or not automation.get("id"):
            continue
        state = state_of(timer)
        if state is None or state == "idle":
            found.append(
                {
                    "automation_id": automation["id"],
                    "alias": automation.get("alias", ""),
                    "timer_entity_id": timer,
                    "reason": "timer_not_found" if state is None else "timer_idle",
                }
            )
    return found


def automations_for(automations: list[dict[str, Any]], timer_entity_id: str) -> list[str]:
    """Ids of the timer automations that belong to one pool helper."""
    return [
        a["id"]
        for a in automations
        if a.get("id") and timer_of(a) == timer_entity_id
    ]
