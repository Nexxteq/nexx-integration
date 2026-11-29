"""Pure floor-map rendering — no Home Assistant imports.

Kept import-free so it can be unit-tested standalone (loaded by file path in
tests, bypassing the package __init__ that imports Home Assistant).
"""
from __future__ import annotations

_HEADER = "Home layout — floors and the areas on each floor:"
_GUARD = (
    "Not every area contains a controllable device; rely on the device "
    "list above for what you can actually control."
)
_UNASSIGNED_HEADING = "No floor assigned"


def format_floor_map(
    ordered_floors: list[tuple[str, list[str]]],
    unassigned: list[str],
) -> str:
    """Render a floor->area map.

    Args:
        ordered_floors: list of (floor_name, [area_name, ...]), already ordered.
            Floors whose area list is empty are skipped.
        unassigned: area names with no floor, already sorted. Rendered last
            under a "No floor assigned" heading when non-empty.

    Returns:
        The text block, or "" when nothing renders (no floors with areas and
        no unassigned areas).
    """
    groups: list[tuple[str, list[str]]] = [
        (name, areas) for name, areas in ordered_floors if areas
    ]
    if unassigned:
        groups.append((_UNASSIGNED_HEADING, unassigned))

    if not groups:
        return ""

    lines: list[str] = [_HEADER]
    for name, areas in groups:
        lines.append(f"- {name}:")
        for area in areas:
            lines.append(f"    - {area}")
    lines.append(_GUARD)
    return "\n".join(lines)
