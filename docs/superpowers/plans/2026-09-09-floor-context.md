# Floor Context Injection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enrich the Assist `api_prompt` sent to the conversation add-on with a floor→area map so the agent knows which areas belong to which floor.

**Architecture:** A pure renderer (`floor_plan.py`, no HA imports, unit-tested by file path) plus an HA-importing wrapper (`floor_context.py`) that reads the floor/area registries and appends the rendered block to `api_prompt`. Three existing call sites that read `llm_api.api_prompt` are wrapped with `enrich_api_prompt(hass, ...)`.

**Tech Stack:** Python 3.11, Home Assistant helpers (`floor_registry`, `area_registry`), pytest.

**Repo/branch:** `nexxteq-integration`, branch `feat/floor-context` (already created; design spec committed at `docs/superpowers/specs/2026-09-09-floor-context-design.md`).

---

## Reference: existing patterns

- Pure module: `exposure_plan.py` — import-free, top-level `from __future__ import annotations` only.
- Its test `tests/test_exposure_plan.py` loads it by file path via `importlib.util.spec_from_file_location` to bypass the package `__init__` (which imports HA).
- HA wrapper: `label_exposure.py` — imports `from homeassistant.helpers import ... registry`.
- Call sites reading `llm_api.api_prompt`: `conversation.py:166`, `__init__.py:293`, `__init__.py:630`.

**HA registry API (verify against installed HA version before use):**
- `from homeassistant.helpers import floor_registry as fr, area_registry as ar`
- `fr.async_get(hass).async_list_floors()` → `FloorEntry` objects with `.floor_id`, `.name`, `.level` (int or None).
- `ar.async_get(hass).async_list_areas()` → `AreaEntry` objects with `.id`, `.name`, `.floor_id` (str or None).

---

## Task 1: Pure floor-map renderer

**Files:**
- Create: `floor_plan.py`
- Test: `tests/test_floor_plan.py`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_floor_plan.py`:

```python
"""Load the pure renderer by file path so we don't trigger the package __init__
(which imports Home Assistant, unavailable in this venv)."""
import importlib.util
from pathlib import Path

_MOD_PATH = Path(__file__).resolve().parent.parent / "floor_plan.py"
_spec = importlib.util.spec_from_file_location("floor_plan", _MOD_PATH)
floor_plan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(floor_plan)
format_floor_map = floor_plan.format_floor_map

HEADER = "Home layout — floors and the areas on each floor:"
GUARD = ("Not every area contains a controllable device; rely on the device "
         "list above for what you can actually control.")


def test_empty_returns_blank():
    assert format_floor_map([], []) == ""


def test_single_floor_no_unassigned():
    out = format_floor_map([("Ground Floor", ["Kitchen", "Living Room"])], [])
    assert out == (
        f"{HEADER}\n"
        "- Ground Floor:\n"
        "    - Kitchen\n"
        "    - Living Room\n"
        f"{GUARD}"
    )


def test_multiple_floors_preserve_given_order():
    out = format_floor_map(
        [("Ground Floor", ["Kitchen"]), ("Basement", ["Batcave"])], []
    )
    assert out == (
        f"{HEADER}\n"
        "- Ground Floor:\n"
        "    - Kitchen\n"
        "- Basement:\n"
        "    - Batcave\n"
        f"{GUARD}"
    )


def test_unassigned_group_listed_last():
    out = format_floor_map(
        [("Ground Floor", ["Kitchen"])], ["Backyard", "Front Yard"]
    )
    assert out == (
        f"{HEADER}\n"
        "- Ground Floor:\n"
        "    - Kitchen\n"
        "- No floor assigned:\n"
        "    - Backyard\n"
        "    - Front Yard\n"
        f"{GUARD}"
    )


def test_floor_with_no_areas_skipped():
    out = format_floor_map(
        [("Empty Floor", []), ("Ground Floor", ["Kitchen"])], []
    )
    assert out == (
        f"{HEADER}\n"
        "- Ground Floor:\n"
        "    - Kitchen\n"
        f"{GUARD}"
    )


def test_only_unassigned_still_renders():
    out = format_floor_map([], ["Backyard"])
    assert out == (
        f"{HEADER}\n"
        "- No floor assigned:\n"
        "    - Backyard\n"
        f"{GUARD}"
    )
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /Users/ruimolefas/Code/nexxteq-integration && .venv/bin/python -m pytest tests/test_floor_plan.py -v`
Expected: FAIL — `floor_plan.py` does not exist / `format_floor_map` undefined.

- [ ] **Step 3: Write minimal implementation**

Create `floor_plan.py`:

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /Users/ruimolefas/Code/nexxteq-integration && .venv/bin/python -m pytest tests/test_floor_plan.py -v`
Expected: PASS (6 tests).

- [ ] **Step 5: Commit**

```bash
cd /Users/ruimolefas/Code/nexxteq-integration
git add floor_plan.py tests/test_floor_plan.py
git commit -m "feat(floor-context): pure floor-map renderer + tests"
```

---

## Task 2: HA-importing wrapper (build block + enrich)

**Files:**
- Create: `floor_context.py`

No unit test — this reads live registries; verified manually in Task 4. (The pure logic it depends on is already covered in Task 1.)

- [ ] **Step 1: Write the implementation**

Create `floor_context.py`:

```python
"""Floor/area context injection for the Assist api_prompt.

Reads Home Assistant's floor + area registries and appends a floor->area map
to the api_prompt sent to the conversation add-on, so the agent knows which
areas belong to which floor. Pure rendering lives in floor_plan.py.
"""
from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, floor_registry as fr

from .floor_plan import format_floor_map

_LOGGER = logging.getLogger(__name__)


def build_floor_map_block(hass: HomeAssistant) -> str:
    """Build the floor->area map text block from the registries.

    Floor-centric: if no floors are defined, returns "" (the entity list
    already carries area info). Fail-soft: any error returns "".
    """
    try:
        floor_reg = fr.async_get(hass)
        area_reg = ar.async_get(hass)

        floors = list(floor_reg.async_list_floors())
        if not floors:
            return ""

        areas = list(area_reg.async_list_areas())

        # Group area names by floor_id.
        by_floor: dict[str, list[str]] = {}
        unassigned: list[str] = []
        valid_floor_ids = {f.floor_id for f in floors}
        for area in areas:
            floor_id = area.floor_id
            if floor_id and floor_id in valid_floor_ids:
                by_floor.setdefault(floor_id, []).append(area.name)
            else:
                unassigned.append(area.name)

        # Order floors by level (None last), then name; sort areas by name.
        def _floor_sort_key(f):
            return (f.level is None, f.level if f.level is not None else 0, f.name)

        ordered_floors: list[tuple[str, list[str]]] = [
            (f.name, sorted(by_floor.get(f.floor_id, [])))
            for f in sorted(floors, key=_floor_sort_key)
        ]

        return format_floor_map(ordered_floors, sorted(unassigned))
    except Exception as err:  # noqa: BLE001 - fail-soft, never break the turn
        _LOGGER.warning("Failed to build floor map block: %s", err)
        return ""


def enrich_api_prompt(hass: HomeAssistant, base_prompt: str) -> str:
    """Return base_prompt with the floor map appended (or unchanged if empty)."""
    block = build_floor_map_block(hass)
    if not block:
        return base_prompt
    if not base_prompt:
        return block
    return f"{base_prompt}\n\n{block}"
```

- [ ] **Step 2: Verify it imports (syntax/import check)**

Run: `cd /Users/ruimolefas/Code/nexxteq-integration && .venv/bin/python -m pytest tests/test_floor_plan.py -q`
Expected: still PASS (unchanged) — confirms `floor_plan.py` unaffected. (Full `floor_context.py` import needs HA, verified live in Task 4.)

- [ ] **Step 3: Commit**

```bash
cd /Users/ruimolefas/Code/nexxteq-integration
git add floor_context.py
git commit -m "feat(floor-context): registry-backed floor map builder + enrich_api_prompt"
```

---

## Task 3: Wire the three call sites

**Files:**
- Modify: `conversation.py` (import + line ~166)
- Modify: `__init__.py` (import + lines ~293 and ~630)

- [ ] **Step 1: conversation.py — add import**

Add near the other local imports at the top of `conversation.py` (after the existing `from .const import ...` / relative imports):

```python
from .floor_context import enrich_api_prompt
```

- [ ] **Step 2: conversation.py — wrap the api_prompt (line ~166)**

Change:

```python
                pushed_api_prompt = llm_api.api_prompt
```

to:

```python
                pushed_api_prompt = enrich_api_prompt(self.hass, llm_api.api_prompt)
```

- [ ] **Step 3: __init__.py — add import**

Add to the relative imports block near the top of `__init__.py`:

```python
from .floor_context import enrich_api_prompt
```

(If `__init__.py` imports submodules lazily/inside functions elsewhere, follow that pattern instead; a top-level import is fine here since `floor_context` only imports HA helpers that `__init__.py` already depends on.)

- [ ] **Step 4: __init__.py — wrap the tools-endpoint api_prompt (line ~293)**

Change:

```python
                "api_prompt": llm_api.api_prompt if llm_api else "",
```

to:

```python
                "api_prompt": (
                    enrich_api_prompt(self._hass, llm_api.api_prompt)
                    if llm_api
                    else ""
                ),
```

- [ ] **Step 5: __init__.py — wrap the voice/chat api_prompt (line ~630)**

Change:

```python
                    pushed_api_prompt = llm_api.api_prompt
```

to:

```python
                    pushed_api_prompt = enrich_api_prompt(
                        self._hass, llm_api.api_prompt
                    )
```

- [ ] **Step 6: Verify pure tests still pass and grep the wiring**

Run:
```bash
cd /Users/ruimolefas/Code/nexxteq-integration
.venv/bin/python -m pytest tests/test_floor_plan.py -q
grep -n "enrich_api_prompt" conversation.py __init__.py
```
Expected: tests PASS; grep shows 1 import + 1 use in `conversation.py`, and 1 import + 2 uses in `__init__.py`. Confirm no remaining bare `= llm_api.api_prompt` assignment feeds `pushed_api_prompt`/the response dict (the tools-endpoint and both push paths are all wrapped).

- [ ] **Step 7: Commit**

```bash
cd /Users/ruimolefas/Code/nexxteq-integration
git add conversation.py __init__.py
git commit -m "feat(floor-context): inject floor map at all three api_prompt call sites"
```

---

## Task 4: Manual live verification + version bump

**Files:**
- Modify: `manifest.json` (version bump)

- [ ] **Step 1: Deploy to the live HA instance and confirm the block appears**

Deploy the integration to the HA instance (rsync + Core restart, per the usual
flow). Then trigger one conversation turn with `SANDBOX_CAPTURE` enabled on the
add-on and grep the add-on logs for `SANDBOX_CAPTURE`; confirm the captured
`api_prompt` ends with the `Home layout — floors and the areas on each floor:`
block and that floors/areas match the HA registries. Confirm floorless areas
appear under `No floor assigned`.

(If unable to deploy in this session, mark this step as a follow-up for the user
and proceed — the pure logic is covered by Task 1 tests.)

- [ ] **Step 2: Bump manifest version**

In `manifest.json`, bump `"version": "1.1.0"` to `"1.2.0"` (new user-facing
capability, backward compatible).

- [ ] **Step 3: Commit**

```bash
cd /Users/ruimolefas/Code/nexxteq-integration
git add manifest.json
git commit -m "chore(floor-context): bump integration version to 1.2.0"
```

---

## Self-review notes

- **Spec coverage:** pure renderer (Task 1) + registry builder & enrich seam (Task 2)
  + all three call sites (Task 3) + manual verification (Task 4). All spec sections
  mapped.
- **Type consistency:** `format_floor_map(ordered_floors, unassigned)` signature is
  identical across Task 1 (def + tests) and Task 2 (call). `enrich_api_prompt(hass,
  base_prompt)` signature identical across Task 2 (def) and Task 3 (calls). Note the
  receiver differs by file: `self.hass` in `conversation.py`, `self._hass` in
  `__init__.py` — reflected in the respective steps.
- **No placeholders:** all code shown in full.
- **Risk:** HA registry attribute/method names (`async_list_floors`, `.level`,
  `.floor_id`) must be confirmed against the installed HA version in Task 2/Task 4;
  the fail-soft `try/except` means a wrong name degrades to "no block appended"
  rather than a broken conversation.
