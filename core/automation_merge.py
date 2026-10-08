"""Pure helpers for safely merging and writing automations.yaml.

No Home Assistant imports — this module is unit-testable on its own. It guards
against a faulty merge corrupting the whole automations file.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import yaml


def check_merge_integrity(
    final: Any, existing: list[dict[str, Any]]
) -> str | None:
    """Return an error string if ``final`` is not safe to write, else ``None``.

    Checks the *structure* of the merged document (not the HA-schema validity of
    each automation): it must be a list of mappings, every entry must have a
    unique non-empty string ``id``, no pre-existing automation may be dropped,
    and the document must survive a YAML dump->load round-trip unchanged.
    """
    if not isinstance(final, list):
        return "merged result is not a list"

    ids: list[str] = []
    for entry in final:
        if not isinstance(entry, dict):
            return "merged result contains a non-mapping entry"
        aid = entry.get("id")
        if not aid or not isinstance(aid, str):
            return "an automation is missing a string id"
        ids.append(aid)

    if len(ids) != len(set(ids)):
        return "duplicate automation id in merged result"

    existing_ids = {
        e.get("id") for e in existing if isinstance(e, dict) and e.get("id")
    }
    if not existing_ids.issubset(set(ids)):
        return "a pre-existing automation would be dropped"

    try:
        reloaded = yaml.safe_load(
            yaml.dump(final, allow_unicode=True, sort_keys=False)
        )
    except yaml.YAMLError as err:
        return f"merged result does not serialize cleanly: {err}"
    if reloaded != final:
        return "serialized automations.yaml does not round-trip"

    return None
