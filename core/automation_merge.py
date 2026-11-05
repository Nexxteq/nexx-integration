"""Pure helpers for safely merging and writing automations.yaml.

No Home Assistant imports — this module is unit-testable on its own. It guards
against a faulty merge corrupting the whole automations file.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import yaml


def config_hash(entry: dict[str, Any]) -> str:
    """Return a stable sha256 hex digest of an automation entry.

    Key order does not matter, so the same configuration always hashes the same.
    Used as an optimistic-concurrency token (``if_match``).
    """
    canonical = json.dumps(
        entry,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def upsert_entry(
    existing: list[dict[str, Any]], entry: dict[str, Any]
) -> list[dict[str, Any]]:
    """Return a new list with ``entry`` replacing the same-id item, or appended.

    Replacement keeps the original position. ``existing`` is never mutated.
    """
    out = copy.deepcopy(existing)
    new = copy.deepcopy(entry)
    for index, item in enumerate(out):
        if isinstance(item, dict) and item.get("id") == new.get("id"):
            out[index] = new
            return out
    out.append(new)
    return out


def _string_id(entry: Any) -> str | None:
    """Return the entry's id if it is a non-empty string, else ``None``."""
    aid = entry.get("id") if isinstance(entry, dict) else None
    return aid if aid and isinstance(aid, str) else None


def _content(entry: Any) -> str:
    """Return an entry's exact content as text, ignoring key order.

    YAML, because it tells ``1``, ``1.0``, ``True`` and ``"1"`` apart, and, unlike
    ``config_hash``, handles the mixed keys an unquoted ``on:`` produces.
    """
    return yaml.dump(entry, allow_unicode=True, sort_keys=True)


def check_merge_integrity(
    final: Any, existing: list[Any], written: list[Any]
) -> str | None:
    """Return an error string if ``final`` is not safe to write, else ``None``.

    Checks the *structure* of the merged document (not the HA-schema validity of
    each automation). ``written`` holds the entries this write adds or replaces.

    - ``final`` must be a list of mappings, and survive a YAML dump->load
      round-trip unchanged.
    - Every written entry must have a non-empty string ``id`` and be in ``final``.
    - Every other entry of ``existing`` must be in ``final`` with the same content,
      with or without an id, so hand-written entries can't be lost unnoticed. The
      only exception is one entry per written id, which the write replaces.
    - ``final`` may hold nothing else.
    - No new duplicate id. One already in the file is left alone. A string id equal
      to an existing non-string id (``"1234"`` beside ``1234``) counts as one.
    """
    if not isinstance(final, list):
        return "merged result is not a list"
    if any(not isinstance(entry, dict) for entry in final):
        return "merged result contains a non-mapping entry"

    written_ids = [_string_id(entry) for entry in written]
    if None in written_ids:
        return "the automation being written is missing a string id"

    existing_ids = Counter(_string_id(entry) for entry in existing)
    non_string_ids = {
        str(entry["id"])
        for entry in existing
        if isinstance(entry, dict)
        and entry.get("id") is not None
        and not isinstance(entry["id"], str)
    }
    for aid, count in Counter(_string_id(entry) for entry in final).items():
        if aid is not None and count > max(1, existing_ids[aid]):
            return "duplicate automation id in merged result"
    if non_string_ids.intersection(written_ids):
        return "duplicate automation id in merged result"

    unexplained = [_content(entry) for entry in final]
    for entry in written:
        content = _content(entry)
        if content not in unexplained:
            return "the automation being written is not in the merged result"
        unexplained.remove(content)

    replaceable = Counter(written_ids)
    for entry in existing:
        content = _content(entry)
        aid = _string_id(entry)
        if content in unexplained:
            unexplained.remove(content)
        elif replaceable[aid] > 0:
            replaceable[aid] -= 1
        else:
            return "a pre-existing automation would be dropped or changed"
    if unexplained:
        return "merged result has an entry nobody wrote"

    try:
        reloaded = yaml.safe_load(
            yaml.dump(final, allow_unicode=True, sort_keys=False)
        )
    except yaml.YAMLError as err:
        return f"merged result does not serialize cleanly: {err}"
    if reloaded != final:
        return "serialized automations.yaml does not round-trip"

    return None


def atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` atomically.

    Writes to a temp file in the same directory, fsyncs it, then ``os.replace``
    over the target — an atomic rename on the same filesystem. A crash or error
    mid-write can never leave a corrupt or half-written automations file.
    """
    path = Path(path)
    directory = path.parent
    fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=".automations.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
