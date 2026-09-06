"""Pure exposure-reconcile planning — no Home Assistant imports.

Kept import-free so it can be unit-tested standalone (loaded by file path in
tests, bypassing the package __init__ that imports Home Assistant).
"""
from __future__ import annotations

from typing import Callable


def plan_exposure_changes(
    all_entity_ids: list[str],
    labeled: set[str],
    current_exposed: Callable[[str], bool],
) -> list[tuple[str, bool]]:
    """Return the minimal [(entity_id, should_expose)] list.

    Desired exposure for an entity is ``entity_id in labeled``. Only entities
    whose current exposure differs from desired are returned (order preserves
    ``all_entity_ids``).
    """
    changes: list[tuple[str, bool]] = []
    for entity_id in all_entity_ids:
        desired = entity_id in labeled
        if current_exposed(entity_id) != desired:
            changes.append((entity_id, desired))
    return changes
