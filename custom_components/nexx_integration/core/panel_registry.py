"""Nexx Panel registration rules (card #87, panel contract v1). Pure, no HA imports.

A panel (the Nexx Panel app on a wall tablet) registers itself over the HA
WebSocket and becomes a media_player. The HA user that registers a panel owns
it: only that user can subscribe to its announcements or rename it.
Contract: docs/contracts/panel-contract.md.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

PANEL_CONTRACT_VERSION = 1
MAX_PANELS_PER_USER = 5
MAX_NAME_LEN = 40
ERRORS = ("invalid_panel_id", "invalid_name", "not_owner", "too_many_panels", "not_registered")
_PANEL_ID = re.compile(r"^[a-z0-9_-]{8,64}$")


def plan_register(
    records: dict[str, dict[str, Any]],
    panel_id: Any,
    name: Any,
    user_id: str,
    area_id: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    """(new record, None) or (None, error code). records: panel_id -> record."""
    if not isinstance(panel_id, str) or not _PANEL_ID.match(panel_id):
        return None, "invalid_panel_id"
    name = " ".join(name.split()) if isinstance(name, str) else ""
    if not name or len(name) > MAX_NAME_LEN:
        return None, "invalid_name"
    current = records.get(panel_id)
    if current is not None and current.get("user_id") != user_id:
        return None, "not_owner"
    if current is None and sum(1 for r in records.values() if r.get("user_id") == user_id) >= MAX_PANELS_PER_USER:
        return None, "too_many_panels"
    area = area_id if isinstance(area_id, str) and area_id else None
    if area is None and current is not None:
        area = current.get("area_id")
    return {"panel_id": panel_id, "name": name, "user_id": user_id, "area_id": area}, None


def owner_error(records: dict[str, dict[str, Any]], panel_id: Any, user_id: str) -> str | None:
    record = records.get(panel_id) if isinstance(panel_id, str) else None
    if record is None:
        return "not_registered"
    return None if record.get("user_id") == user_id else "not_owner"


def message_from_media_id(media_id: str) -> str | None:
    """The spoken text of a TTS media-source id, to show on screen (None if unknown)."""
    parsed = urlparse(media_id)
    if parsed.scheme != "media-source" or parsed.netloc != "tts":
        return None
    values = parse_qs(parsed.query).get("message")
    return values[0] if values else None
