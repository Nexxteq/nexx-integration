"""Timer contract v1: pure rules shared by the timer store, the tool callback
and the timer entities (docs/contracts/timer-contract.md). No HA imports.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

CONTRACT_VERSION = 1

MODES = ("for_duration", "after_delay")
ACTIONS = ("turn_on", "turn_off", "toggle")
STATES = ("active", "paused")
OPPOSITE = {"turn_on": "turn_off", "turn_off": "turn_on", "toggle": "toggle"}

MAX_DURATION_SECONDS = 86400
MAX_ENTITIES = 20
MAX_NAME_LENGTH = 100
MAX_TIMERS = 50

ENTITY_PREFIX = "timer.hga_"
_ID_RE = re.compile(r"^[0-9a-f]{8}$")
_ENTITY_ID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

ATTRIBUTE_KEYS = ("mode", "entity_ids", "start_action", "end_action")


def timer_entity_id(timer_id: str) -> str:
    return f"{ENTITY_PREFIX}{timer_id}"


def is_timer_entity_id(entity_id: Any) -> bool:
    """True for a contract timer entity (``timer.hga_<8 hex>``), never for the
    old pool helpers ``timer.hga_1..5``."""
    return (
        isinstance(entity_id, str)
        and entity_id.startswith(ENTITY_PREFIX)
        and bool(_ID_RE.match(entity_id[len(ENTITY_PREFIX):]))
    )


def _valid_entity_ids(value: Any) -> bool:
    return (
        isinstance(value, list)
        and 1 <= len(value) <= MAX_ENTITIES
        and all(isinstance(e, str) and _ENTITY_ID_RE.match(e) for e in value)
    )


def _valid_duration(value: Any) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 1 <= value <= MAX_DURATION_SECONDS
    )


def _whole_seconds(value: Any) -> Any:
    """LLM tool args often carry 90.0 for 90; keep whole floats as ints."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _is_iso(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def record_problems(record: dict[str, Any]) -> list[str]:
    """What is wrong with a stored timer record; empty when it is valid."""
    problems: list[str] = []
    timer_id = record.get("id")
    if not isinstance(timer_id, str) or not _ID_RE.match(timer_id):
        problems.append("id")
    elif record.get("timer_entity_id") != timer_entity_id(timer_id):
        problems.append("timer_entity_id")
    name = record.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME_LENGTH:
        problems.append("name")
    mode = record.get("mode")
    if mode not in MODES:
        problems.append("mode")
    if not _valid_entity_ids(record.get("entity_ids")):
        problems.append("entity_ids")
    start = record.get("start_action")
    if mode == "after_delay" and start is not None:
        problems.append("start_action")
    if mode == "for_duration" and start not in ACTIONS:
        problems.append("start_action")
    if record.get("end_action") not in ACTIONS:
        problems.append("end_action")
    if not _valid_duration(record.get("duration_seconds")):
        problems.append("duration_seconds")
    if not _is_iso(record.get("created_at")):
        problems.append("created_at")
    state = record.get("state")
    finishes_at = record.get("finishes_at")
    remaining = record.get("remaining_seconds")
    if state not in STATES:
        problems.append("state")
    elif state == "active":
        if not _is_iso(finishes_at):
            problems.append("finishes_at")
        if remaining is not None:
            problems.append("remaining_seconds")
    else:  # paused
        if finishes_at is not None:
            problems.append("finishes_at")
        if not _valid_duration(remaining):
            problems.append("remaining_seconds")
    return problems


def _duration_label(seconds: int) -> str:
    if seconds % 3600 == 0:
        return f"{seconds // 3600} h"
    if seconds % 60 == 0:
        return f"{seconds // 60} min"
    if seconds < 60:
        return f"{seconds} s"
    return f"{seconds // 60} min {seconds % 60} s"


def default_name(mode: str, entity_ids: list[str], duration_seconds: int) -> str:
    if len(entity_ids) == 1:
        subject = entity_ids[0].split(".", 1)[1].replace("_", " ").capitalize()
    else:
        subject = f"{len(entity_ids)} devices"
    word = "for" if mode == "for_duration" else "in"
    return f"{subject} {word} {_duration_label(duration_seconds)}"


def normalise_create(args: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Turn ``_timer_create`` args into the fields of a new record.

    Returns ``(plan, None)`` or ``(None, "invalid_args")``.
    """
    mode = args.get("mode")
    action = args.get("action")
    entity_ids = args.get("entity_ids")
    duration = _whole_seconds(args.get("duration_seconds"))
    end = args.get("end_action")
    name = args.get("name")
    if (
        mode not in MODES
        or action not in ACTIONS
        or not _valid_entity_ids(entity_ids)
        or not _valid_duration(duration)
        or (end is not None and end not in ACTIONS)
        or (name is not None and not isinstance(name, str))
    ):
        return None, "invalid_args"
    entity_ids = list(dict.fromkeys(entity_ids))
    if mode == "for_duration":
        start_action, end_action = action, end or OPPOSITE[action]
    else:
        start_action, end_action = None, action
    name = (name or "").strip()[:MAX_NAME_LENGTH] or default_name(
        mode, entity_ids, duration
    )
    return {
        "name": name,
        "mode": mode,
        "entity_ids": entity_ids,
        "start_action": start_action,
        "end_action": end_action,
        "duration_seconds": duration,
    }, None


def entity_attributes(record: dict[str, Any]) -> dict[str, Any]:
    """The extra state attributes a contract timer entity carries."""
    attrs: dict[str, Any] = {"nexx_timer": CONTRACT_VERSION}
    for key in ATTRIBUTE_KEYS:
        value = record[key]
        attrs[key] = list(value) if isinstance(value, list) else value
    return attrs


def cancel_target(args: Any) -> tuple[str | None, str | None]:
    """The timer id a ``_timer_cancel`` call names: exactly one of ``id`` or a
    contract ``timer_entity_id``. Returns ``(id, None)`` or ``(None, "invalid_args")``."""
    if not isinstance(args, dict):
        return None, "invalid_args"
    timer_id = args.get("id")
    entity_id = args.get("timer_entity_id")
    if (timer_id is None) == (entity_id is None):
        return None, "invalid_args"
    if timer_id is not None:
        if isinstance(timer_id, str) and _ID_RE.match(timer_id):
            return timer_id, None
        return None, "invalid_args"
    if is_timer_entity_id(entity_id):
        return entity_id[len(ENTITY_PREFIX):], None
    return None, "invalid_args"


def legacy_cancel_args(tool_name: str, tool_args: Any) -> dict[str, Any] | None:
    """The old app's ``cancel_timed_action`` call as ``_timer_cancel`` args.

    None when it is another tool, or when it names an old pool helper
    (``timer.hga_1..5``): that one goes to the legacy cancel path (cancel the
    helper, delete its ``[HGA Timer`` automation)."""
    if tool_name != "cancel_timed_action" or not isinstance(tool_args, dict):
        return None
    entity_id = tool_args.get("timer_entity_id")
    if not is_timer_entity_id(entity_id):
        return None
    return {"timer_entity_id": entity_id}
